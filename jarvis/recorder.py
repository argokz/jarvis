"""Запись IP-камер: круглосуточно фрагментами по 10 минут, отметки движения с кадром и утренняя сводка.

Одно подключение к камере на запись: ffmpeg пишет облегчённый поток в MP4 без перекодирования (звук — в AAC)
и параллельно отдаёт кадры 160×90 в оттенках серого два раза в секунду — по ним ядро замечает движение.
На событие берётся кадр из основного потока (чётче). Старое удаляется само, когда записи больше лимита.

Файлы: <data>/recordings/<камера>/ГГГГММДД-ЧЧММСС.mp4, events.jsonl и events/<id>.jpg.
MP4 фрагментированный: недописанный файл тоже играет, а оборванная запись не теряется.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

PLAY_KEEP = 12          # пересобранных для просмотра записей храним столько
log = logging.getLogger(__name__)

SEGMENT_SEC = 600
W, H = 160, 90                        # кадр для детектора
FRAME = W * H
DETECT_FPS = 2
PIXEL_DELTA = 28                      # насколько пиксель должен измениться, чтобы считаться «движением»
MOTION_SHARE = 0.012                  # доля изменившихся пикселей: выше — движение
GLOBAL_SHARE = 0.45                   # изменилось почти всё: включилась ИК-подсветка или свет — не событие
START_FRAMES = 2                      # кадров движения подряд, чтобы открыть событие
QUIET_SEC = 8.0                       # без движения столько — событие закончено
SCAN_SHOTS = 4                        # пока идёт событие, ещё кадров — первый часто ловит только край движения
SCAN_EVERY = 3.0
LIVING_WORDS = ("человек", "кошка", "собака")
SEGMENT_RE = re.compile(r"(\d{8}-\d{6})\.mp4$")


@dataclass
class Event:
    id: str
    camera: str
    start: float
    end: float
    peak: float                       # наибольшая доля движущихся пикселей
    thumb: bool = False
    note: str = ""                    # что увидел ассистент (сводка или вопрос владельца)
    labels: list = field(default_factory=list)   # что нашёл детектор: «человек», «кошка», «машина»
    who: list = field(default_factory=list)      # кого узнал по фото: «Мама», «Лаки»
    reason: str = "движение"                     # движение | датчик присутствия

    def public(self) -> dict:
        return asdict(self)


def motion_share(prev: bytes, cur: bytes, delta: int = PIXEL_DELTA) -> float:
    """Доля пикселей, изменившихся сильнее delta (кадры одного размера, оттенки серого)."""
    if not prev or len(prev) != len(cur):
        return 0.0
    changed = sum(1 for a, b in zip(prev[::2], cur[::2]) if abs(a - b) > delta)   # каждый второй пиксель хватает
    return changed / (len(cur) // 2 or 1)


class Detector:
    """Кадры → события: начало после START_FRAMES кадров движения подряд, конец после QUIET_SEC тишины."""

    def __init__(self, share: float = MOTION_SHARE):
        self.share = share
        self.prev = b""
        self.run = 0
        self.open: tuple[float, float] | None = None      # (начало, пик)
        self.last_motion = 0.0

    def feed(self, frame: bytes, now: float) -> tuple[str, float, float] | None:
        """→ ("start", начало, пик) | ("end", начало, пик) | None."""
        s = motion_share(self.prev, frame)
        self.prev = frame
        moving = self.share < s < GLOBAL_SHARE
        if self.open:
            if moving:
                self.last_motion = now
                self.open = (self.open[0], max(self.open[1], s))
            elif now - self.last_motion >= QUIET_SEC:
                start, peak = self.open
                self.open, self.run = None, 0
                return "end", start, peak
            return None
        self.run = self.run + 1 if moving else 0
        if self.run >= START_FRAMES:
            self.open, self.last_motion = (now, s), now
            return "start", now, s
        return None


def segment_start(path: Path) -> float | None:
    m = SEGMENT_RE.search(path.name)
    if not m:
        return None
    return datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").timestamp()


@dataclass
class CamRec:
    id: str
    name: str
    url: str                           # облегчённый поток — запись и детектор
    snap_url: str                      # основной поток — кадр события
    dir: Path
    events: list[Event] = field(default_factory=list)
    task: asyncio.Task | None = None
    proc: object = None
    state: str = "остановлена"
    mute_until: float = 0.0            # камеру поворачивают — весь кадр меняется, это не движение
    frames: object = None              # камеры устройств и ПК: fn() → async-итератор JPEG-кадров (вместо RTSP)
    keep_sec: float | None = None      # хранить не дольше (камеры устройств — сутки); None — только общий лимит
    last_jpeg: bytes = b""             # последний кадр — он же кадр события у камер устройств


class Recorder:
    def __init__(self, root: Path, cap_bytes: int = 30 * 1024**3, spawn=None, probe=None, notify=None,
                 clock=time.time):
        self.root = root
        self.cap = cap_bytes
        self._spawn = spawn or asyncio.create_subprocess_exec
        self._probe = probe                 # async fn(url) -> JPEG (кадр события)
        self.notify = notify                # fn(dict) — в ленту событий приложения
        self._clock = clock
        self.cams: dict[str, CamRec] = {}
        self._last_clean = 0.0
        self.on_event = None                # async fn(rec, ev) — кто в кадре (распознавание), после кадра события
        self.on_scan = None                 # async fn(rec, ev, jpeg) -> bool — ещё кадр события; True — нашли, хватит
        self.send_photos = None             # async fn([(jpeg, подпись)]) — отправить кадры владельцу (Telegram)

    # --- какие камеры писать -------------------------------------------------------------------------
    def configure(self, cams: dict[str, tuple[str, str, str]]) -> None:
        """{id: (имя, адрес записи, адрес кадра)}: новые — начать, пропавшие — остановить, записи остаются."""
        for cid in list(self.cams):
            if self.cams[cid].frames is not None:
                continue                                   # камеры устройств настраивает configure_frames
            if cid not in cams or (self.cams[cid].url, self.cams[cid].snap_url) != cams[cid][1:]:
                self.stop(cid)
        for cid, (name, url, snap) in cams.items():
            if cid in self.cams:
                self.cams[cid].name = name
                continue
            d = self.root / cid
            (d / "events").mkdir(parents=True, exist_ok=True)
            rec = CamRec(cid, name, url, snap, d, events=self._load_events(d))
            self.cams[cid] = rec
            with contextlib.suppress(RuntimeError):       # без цикла событий (тесты) — только настройка
                rec.task = asyncio.get_running_loop().create_task(self._run(rec))

    def configure_frames(self, cams: dict[str, tuple[str, object]], keep_sec: float = 86400) -> None:
        """Камеры устройств и ПК: {id: (имя, fn() → async-итератор JPEG)}. Пропавшие из списка — остановить."""
        for cid in [c for c, r in self.cams.items() if r.frames is not None and c not in cams]:
            self.stop(cid)
        for cid, (name, frames) in cams.items():
            if cid in self.cams:
                self.cams[cid].name = name
                continue
            d = self.root / cid
            (d / "events").mkdir(parents=True, exist_ok=True)
            rec = CamRec(cid, name, "", "", d, events=self._load_events(d), frames=frames, keep_sec=keep_sec)
            self.cams[cid] = rec
            with contextlib.suppress(RuntimeError):
                rec.task = asyncio.get_running_loop().create_task(self._run(rec))

    def kick(self, cid: str) -> None:
        """Камера устройства вернулась в сеть — не ждать паузу между попытками, писать сразу."""
        rec = self.cams.get(cid)
        if rec and rec.frames is not None and rec.state != "пишет" and rec.task:
            rec.task.cancel()
            with contextlib.suppress(RuntimeError):
                rec.task = asyncio.get_running_loop().create_task(self._run(rec))

    def mute(self, cid: str, seconds: float = 8.0) -> None:
        """Не считать движением ближайшие seconds: камеру поворачивают."""
        if cid in self.cams:
            self.cams[cid].mute_until = self._clock() + seconds

    def stop(self, cid: str) -> None:
        rec = self.cams.pop(cid, None)
        if rec and rec.task:
            rec.task.cancel()
        if rec and rec.proc and getattr(rec.proc, "returncode", 0) is None:
            with contextlib.suppress(ProcessLookupError):
                rec.proc.terminate()

    def args(self, rec: CamRec) -> list[str]:
        if rec.frames is not None:                         # JPEG-кадры на вход → H.264 (не шире 960) + детектор
            return ["ffmpeg", "-loglevel", "error", "-f", "mjpeg", "-use_wallclock_as_timestamps", "1", "-i", "-",
                    "-map", "0:v:0", "-vf", "scale='min(960,iw)':-2", "-c:v", "libx264", "-preset", "veryfast",
                    "-crf", "28", "-pix_fmt", "yuv420p", "-g", "20", "-fps_mode", "vfr",
                    "-f", "segment", "-segment_time", str(SEGMENT_SEC), "-segment_format", "mp4",
                    "-segment_format_options", "movflags=+frag_keyframe+empty_moov+default_base_moof",
                    "-reset_timestamps", "1", "-strftime", "1", str(rec.dir / "%Y%m%d-%H%M%S.mp4"),
                    "-map", "0:v:0", "-vf", f"fps={DETECT_FPS},scale={W}:{H},format=gray", "-f", "rawvideo", "-"]
        return ["ffmpeg", "-loglevel", "error", "-rtsp_transport", "tcp", "-timeout", "10000000", "-i", rec.url,
                "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac", "-b:a", "32k",
                "-f", "segment", "-segment_time", str(SEGMENT_SEC), "-segment_format", "mp4",
                "-segment_format_options", "movflags=+frag_keyframe+empty_moov+default_base_moof",
                "-reset_timestamps", "1", "-strftime", "1", str(rec.dir / "%Y%m%d-%H%M%S.mp4"),
                "-map", "0:v:0", "-vf", f"fps={DETECT_FPS},scale={W}:{H},format=gray", "-f", "rawvideo", "-"]

    async def _run(self, rec: CamRec) -> None:
        backoff = 5.0
        while True:
            det = Detector()
            started = self._clock()
            feeder = None
            try:
                rec.proc = await self._spawn(
                    *self.args(rec), stdin=asyncio.subprocess.PIPE if rec.frames else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                if rec.frames is not None:
                    feeder = asyncio.get_running_loop().create_task(self._feed(rec, rec.proc))
                rec.state = "пишет"
                while True:
                    frame = await rec.proc.stdout.readexactly(FRAME)
                    now = self._clock()
                    if now < rec.mute_until:
                        det.prev, det.run = frame, 0      # поворот: сравнивать будем с новым видом
                        continue
                    hit = det.feed(frame, now)
                    if hit:
                        await self._on_motion(rec, *hit)
            except asyncio.IncompleteReadError:
                pass
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("запись %s", rec.name)
            finally:
                if feeder:
                    feeder.cancel()
            if det.open:                                   # поток оборвался посреди события — закрываем его
                await self._on_motion(rec, "end", *det.open)
            rec.state = "нет связи с камерой — повторю"
            log.warning("запись %s: поток прервался, повтор через %.0f с", rec.name, backoff)   # без адреса: там пароль
            backoff = 5.0 if self._clock() - started > 120 else min(backoff * 2, 120.0)
            await asyncio.sleep(backoff)

    async def _feed(self, rec: CamRec, proc) -> None:
        """Кадры камеры устройства → в ffmpeg. Камера пропала (приложение закрыли) — конец потока, ffmpeg
        дописывает фрагмент, и запись ждёт, когда камера вернётся."""
        try:
            async for jpg in rec.frames():
                rec.last_jpeg = jpg
                proc.stdin.write(jpg)
                await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with contextlib.suppress(Exception):
                proc.stdin.close()

    async def _on_motion(self, rec: CamRec, kind: str, start: float, peak: float) -> None:
        if kind == "start":
            ev = Event(f"{int(start)}-{secrets.token_hex(2)}", rec.id, start, start, peak)
            rec.events.append(ev)
            if rec.frames is not None and rec.last_jpeg:   # камера устройства: кадр уже есть
                with contextlib.suppress(OSError):
                    (rec.dir / "events" / f"{ev.id}.jpg").write_bytes(rec.last_jpeg)
                    ev.thumb = True
                if self.notify:
                    self.notify({"type": "camera_motion", "camera": rec.id, "name": rec.name, "event": ev.public()})
                if self.on_event:
                    asyncio.get_running_loop().create_task(self._look(rec, ev))
            elif self._probe:                  # кадр — фоном: запись и детектор не ждут камеру
                asyncio.get_running_loop().create_task(self._snap(rec, ev))
            elif self.notify:
                self.notify({"type": "camera_motion", "camera": rec.id, "name": rec.name, "event": ev.public()})
            return
        ev = next((e for e in reversed(rec.events) if e.start == start), None)
        if ev:
            ev.end, ev.peak = self._clock(), max(ev.peak, peak)
            self._append(rec, ev)

    async def _snap(self, rec: CamRec, ev: Event) -> None:
        with contextlib.suppress(Exception):
            (rec.dir / "events" / f"{ev.id}.jpg").write_bytes(await self._probe(rec.snap_url))
            ev.thumb = True
        if self.notify:
            self.notify({"type": "camera_motion", "camera": rec.id, "name": rec.name, "event": ev.public()})
        if self.on_event and ev.thumb:
            await self.on_event(rec, ev)
            await self._scan(rec, ev)

    async def _look(self, rec: CamRec, ev: Event) -> None:
        await self.on_event(rec, ev)
        await self._scan(rec, ev)

    @staticmethod
    def living(ev: Event) -> bool:
        return bool(ev.who) or any(w in label for label in ev.labels for w in LIVING_WORDS)

    async def _scan(self, rec: CamRec, ev: Event) -> None:
        """В первом кадре события никого — досмотреть ещё несколько, пока событие идёт: человек к этому
        времени обычно уже в кадре целиком (так ловится и сам владелец у калитки)."""
        if self.on_scan is None or self.living(ev):
            return
        for _ in range(SCAN_SHOTS):
            await asyncio.sleep(SCAN_EVERY)
            if ev.end > ev.start and self._clock() - ev.end > SCAN_EVERY:
                return                                           # событие давно кончилось
            try:
                jpg = rec.last_jpeg if rec.frames is not None else (await self._probe(rec.snap_url) if self._probe else b"")
            except Exception:  # noqa: BLE001 — камера не дала кадр: следующая попытка
                continue
            if jpg and await self.on_scan(rec, ev, jpg):
                return

    # --- события на диске ----------------------------------------------------------------------------
    @staticmethod
    def _load_events(d: Path) -> list[Event]:
        out: dict[str, Event] = {}
        with contextlib.suppress(OSError):
            for line in (d / "events.jsonl").read_text().splitlines():
                with contextlib.suppress(ValueError, TypeError):
                    e = Event(**json.loads(line))
                    out[e.id] = e                          # поздняя строка (заметка) перекрывает раннюю
        return sorted(out.values(), key=lambda e: e.start)

    @staticmethod
    def _append(rec: CamRec, ev: Event) -> None:
        with contextlib.suppress(OSError), (rec.dir / "events.jsonl").open("a") as f:
            f.write(json.dumps(ev.public(), ensure_ascii=False) + "\n")

    def note(self, cid: str, eid: str, text: str) -> None:
        rec = self.cams.get(cid)
        ev = next((e for e in rec.events if e.id == eid), None) if rec else None
        if ev:
            ev.note = text[:500]
            self._append(rec, ev)

    def find_event(self, eid: str) -> tuple[CamRec, Event]:
        for rec in self.cams.values():
            for ev in rec.events:
                if ev.id == eid:
                    return rec, ev
        raise KeyError(eid)

    def thumb(self, eid: str) -> Path | None:
        try:
            rec, ev = self.find_event(eid)
        except KeyError:
            return None
        p = rec.dir / "events" / f"{eid}.jpg"
        return p if ev.thumb and p.exists() else None

    # --- что записано ---------------------------------------------------------------------------------
    def segments(self, cid: str, since: float = 0, until: float = 1e12) -> list[dict]:
        rec = self.cams.get(cid)
        if not rec:
            return []
        files = sorted((p for p in rec.dir.glob("*.mp4") if segment_start(p)), key=lambda p: p.name)
        out = []
        for i, p in enumerate(files):
            start = segment_start(p)
            end = segment_start(files[i + 1]) if i + 1 < len(files) else p.stat().st_mtime
            if end >= since and start <= until:
                out.append({"file": p.name, "start": start, "end": max(end, start), "size": p.stat().st_size,
                            "live": i + 1 == len(files) and rec.state == "пишет"})
        return out

    def events(self, cid: str = "", since: float = 0, until: float = 1e12) -> list[Event]:
        recs = [self.cams[cid]] if cid in self.cams else list(self.cams.values()) if not cid else []
        return sorted((e for r in recs for e in r.events if since <= e.start <= until), key=lambda e: e.start)

    def file(self, cid: str, name: str) -> Path | None:
        rec = self.cams.get(cid)
        if not rec or not SEGMENT_RE.fullmatch(name):
            return None
        p = rec.dir / name
        return p if p.is_file() else None

    async def playable(self, cid: str, name: str) -> Path | None:
        """Запись для просмотра в приложении. Пишется она «кусочками» (fragmented MP4, чтобы читалась ещё во
        время записи), а плееру Android такой файл приходится обойти целиком мелкими запросами — полминуты
        дома и минуты через Tailscale. Пересобираем без перекодирования (доли секунды) в обычный MP4
        с оглавлением в начале и отдаём его; копии — в .play/, последние PLAY_KEEP."""
        src = self.file(cid, name)
        if src is None:
            return None
        out_dir = src.parent / ".play"
        out = out_dir / name
        with contextlib.suppress(OSError):
            if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
                return out
        out_dir.mkdir(exist_ok=True)
        tmp = out.with_suffix(".tmp.mp4")
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-v", "error", "-y", "-i", str(src), "-c", "copy", "-movflags", "+faststart", str(tmp),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(proc.communicate(), 60)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            return src
        if proc.returncode != 0 or not tmp.is_file():
            log.warning("запись %s/%s: не пересобралась (%s) — отдаю как есть", cid, name, err.decode()[-200:])
            with contextlib.suppress(OSError):
                tmp.unlink()
            return src
        tmp.replace(out)
        for old in sorted(out_dir.glob("*.mp4"), key=lambda q: q.stat().st_mtime)[:-PLAY_KEEP]:
            with contextlib.suppress(OSError):
                old.unlink()
        return out

    def status(self) -> list[dict]:
        used = sum(p.stat().st_size for r in self.cams.values() for p in r.dir.glob("*.mp4"))
        return [{"id": r.id, "name": r.name, "state": r.state, "events": len(r.events), "used": used, "cap": self.cap}
                for r in self.cams.values()]

    # --- место на диске --------------------------------------------------------------------------------
    def clean(self) -> int:
        """Камеры устройств — не старше keep_sec; всего больше лимита — старые фрагменты до 90% лимита.
        События старше оставшихся записей — тоже."""
        removed = 0
        for rec in self.cams.values():
            if rec.keep_sec:
                edge = self._clock() - rec.keep_sec
                for p in rec.dir.glob("*.mp4"):
                    if (segment_start(p) or edge) < edge:
                        p.unlink(missing_ok=True)
                        removed += 1
        files = sorted((p for r in self.cams.values() for p in r.dir.glob("*.mp4") if segment_start(p)),
                       key=lambda p: segment_start(p) or 0)
        total = sum(p.stat().st_size for p in files)
        first_pass = removed
        while files and total > self.cap * (0.9 if removed > first_pass else 1.0) and len(files) > 1:
            p = files.pop(0)
            total -= p.stat().st_size
            p.unlink(missing_ok=True)
            removed += 1
        if removed:
            for rec in self.cams.values():
                kept = [segment_start(p) for p in rec.dir.glob("*.mp4") if segment_start(p)]
                oldest = min(kept) if kept else self._clock()
                gone = [e for e in rec.events if e.start < oldest]
                for e in gone:
                    (rec.dir / "events" / f"{e.id}.jpg").unlink(missing_ok=True)
                rec.events = [e for e in rec.events if e.start >= oldest]
                with contextlib.suppress(OSError):
                    (rec.dir / "events.jsonl").write_text(
                        "".join(json.dumps(e.public(), ensure_ascii=False) + "\n" for e in rec.events))
        return removed

    async def tick(self) -> None:
        """Такт планировщика: раз в 10 минут — проверить место."""
        if self._clock() - self._last_clean >= 600:
            self._last_clean = self._clock()
            removed = await asyncio.to_thread(self.clean)
            if removed:
                log.info("записи камер: удалено старых фрагментов — %d", removed)


SUMMARY_PROMPT = (
    "Ты смотришь кадры с домашней камеры видеонаблюдения «{name}» за последние сутки: каждый кадр — начало "
    "события движения, подпись — время. Коротко, по-русски, 2–5 строк: что происходило (люди, машины, животные, "
    "доставка), когда и есть ли что-то необычное или тревожное. Если на кадрах ничего важного — так и скажи. "
    "Не выдумывай того, чего не видно."
)


def pick(events: list[Event], limit: int = 12) -> list[Event]:
    """Не больше limit событий с кадром, равномерно по времени, в приоритете — с большим движением."""
    withthumb = [e for e in events if e.thumb]
    if len(withthumb) <= limit:
        return withthumb
    step = len(withthumb) / limit
    chunks = [withthumb[int(i * step):int((i + 1) * step)] for i in range(limit)]
    return [max(c, key=lambda e: e.peak) for c in chunks if c]


class Summary:
    """Утренняя сводка по камерам дешёвой моделью: раз в сутки в заданное время."""

    def __init__(self, recorder: Recorder, ask, send, at_fn=lambda: "08:00", clock=time.time):
        self.rec, self.ask, self.send, self.at_fn, self._clock = recorder, ask, send, at_fn, clock
        self.done_day = ""
        self.last: dict = {}

    async def tick(self) -> None:
        at = (self.at_fn() or "").strip()
        if not re.fullmatch(r"\d{1,2}:\d{2}", at):
            return
        now = datetime.fromtimestamp(self._clock())
        day = now.strftime("%Y-%m-%d")
        h, m = map(int, at.split(":"))
        if self.done_day == day or (now.hour, now.minute) < (h, m):
            return
        self.done_day = day
        with contextlib.suppress(Exception):
            text = await self.build()
            if text:
                await self.send(text)

    async def build(self, hours: float = 24) -> str:
        since = self._clock() - hours * 3600
        parts = []
        for rec in list(self.rec.cams.values()):
            evs = self.rec.events(rec.id, since)
            if not evs:
                parts.append(f"📹 {rec.name}: движения за сутки не было.")
                continue
            chosen = pick(evs)
            images = []
            for e in chosen:
                p = rec.dir / "events" / f"{e.id}.jpg"
                with contextlib.suppress(OSError):
                    images.append((datetime.fromtimestamp(e.start).strftime("%d.%m %H:%M"), p.read_bytes()))
            text = await self.ask(SUMMARY_PROMPT.format(name=rec.name), images) if images else ""
            head = f"📹 {rec.name}: событий движения — {len(evs)}"
            parts.append(head + (f"\n{text.strip()}" if text else "."))
        self.last = {"at": self._clock(), "text": "\n\n".join(parts)}
        return self.last["text"]


def day_bounds(day: str) -> tuple[float, float]:
    """«2026-12-01» → начало и конец суток (местное время)."""
    d = datetime.strptime(day, "%Y-%m-%d")
    return d.timestamp(), (d + timedelta(days=1)).timestamp()
