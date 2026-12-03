"""Камеры: смотреть вебкамеру ПК и камеры телефона/планшета с любого устройства владельца.

Все кадры идут через ядро обычным MJPEG — так поток открывается где угодно (окно ПК, телефон, браузер)
без WebRTC и без прямой связи между устройствами.

- Вебкамера ПК: ffmpeg берёт готовый MJPEG с /dev/video* без перекодирования — только пока кто-то смотрит.
- Камера устройства: приложение на нём, если там включено «Разрешить смотреть камеру», держит WebSocket
  с ядром и шлёт JPEG-кадры — тоже только пока кто-то смотрит. Ядро говорит ему, кто смотрит: на устройстве
  видна плашка, и её можно остановить.
- Смотреть может только владелец. Ссылка на поток — с одноразовым билетом на минуту: <img> не умеет
  заголовок Authorization, а токен в адресе попал бы в журнал.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import time
from urllib.parse import quote
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

TICKET_TTL = 60.0
STOP_GRACE = 3.0              # зритель переподключается (поворот экрана) — источник не гасим сразу
MAX_FRAME = 2_000_000
BOUNDARY = "jarvisframe"
SOI, EOI = b"\xff\xd8", b"\xff\xd9"


class CameraError(Exception):
    pass


@dataclass
class Source:
    id: str
    name: str
    kind: str                                  # pc | device | ip
    viewers: dict[int, str] = field(default_factory=dict)       # номер зрителя → кто смотрит
    queues: dict[int, asyncio.Queue] = field(default_factory=dict)
    on_viewers: object = None                  # async fn(names) — устройству: кто смотрит, старт/стоп
    stop_task: asyncio.Task | None = None
    feed: object = None                        # Feed для ПК и IP-камер: ffmpeg, пока есть зрители

    def push(self, frame: bytes) -> None:
        for q in self.queues.values():
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()             # отстающему зрителю — самый свежий кадр, а не очередь старых
            q.put_nowait(frame)

    def info(self) -> dict:
        return {"id": self.id, "name": self.name, "kind": self.kind, "watching": sorted(set(self.viewers.values()))}


def end(q: asyncio.Queue) -> None:
    """Сказать зрителю «поток кончился», даже если его очередь полна."""
    if q.full():
        with contextlib.suppress(asyncio.QueueEmpty):
            q.get_nowait()
    q.put_nowait(None)


def split_jpegs(buf: bytearray) -> list[bytes]:
    """Вынуть из буфера целые JPEG (от FFD8 до FFD9); остаток остаётся в буфере."""
    out = []
    while True:
        start = buf.find(SOI)
        if start < 0:
            buf.clear()
            return out
        end = buf.find(EOI, start + 2)
        if end < 0:
            del buf[:start]
            return out
        out.append(bytes(buf[start:end + 2]))
        del buf[:end + 2]


class Feed:
    """Поток кадров от ffmpeg; запускается и гасится хабом по числу зрителей."""
    label = "камера"

    def __init__(self, spawn=None):
        self._spawn = spawn or asyncio.create_subprocess_exec
        self._proc = None
        self._task: asyncio.Task | None = None

    def args(self) -> list[str]:
        raise NotImplementedError

    async def start(self, push) -> None:
        if self._task:
            return
        try:
            self._proc = await self._spawn(*self.args(), stdin=asyncio.subprocess.DEVNULL,
                                           stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except FileNotFoundError as e:
            raise CameraError("на компьютере нет ffmpeg") from e

        async def pump():
            buf = bytearray()
            while chunk := await self._proc.stdout.read(65536):
                buf += chunk
                for frame in split_jpegs(buf):
                    push(frame)
                if len(buf) > MAX_FRAME:
                    buf.clear()
            log.info("%s: поток закончился", self.label)   # адрес не пишем: в нём пароль камеры

        self._task = asyncio.create_task(pump())

    async def stop(self) -> None:
        proc, task, self._proc, self._task = self._proc, self._task, None, None
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 3)
        if task:
            task.cancel()


class PcCamera(Feed):
    """Вебкамера этого ПК: готовый MJPEG с /dev/video* без перекодирования."""
    label = "вебкамера ПК"

    def __init__(self, device: str = "/dev/video0", size: str = "1280x720", fps: int = 10, spawn=None):
        super().__init__(spawn)
        self.device, self.size, self.fps = device, size, fps

    @property
    def present(self) -> bool:
        return Path(self.device).exists()

    def args(self) -> list[str]:
        return ["ffmpeg", "-loglevel", "error", "-f", "v4l2", "-input_format", "mjpeg", "-video_size", self.size,
                "-framerate", str(self.fps), "-i", self.device, "-c:v", "copy", "-f", "mjpeg", "-"]


class RtspCamera(Feed):
    """IP-камера по RTSP (H.264/H.265) → MJPEG для просмотра где угодно: 10 кадров/с, не шире 1280."""
    label = "IP-камера"

    def __init__(self, url: str, fps: int = 10, width: int = 1280, spawn=None):
        super().__init__(spawn)
        self.url, self.fps, self.width = url, fps, width

    def args(self) -> list[str]:
        return ["ffmpeg", "-loglevel", "error", "-rtsp_transport", "tcp", "-timeout", "8000000", "-i", self.url,
                "-an", "-vf", f"fps={self.fps},scale='min({self.width},iw)':-2", "-q:v", "6", "-f", "mjpeg", "-"]


HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
PATH_RE = re.compile(r"/[A-Za-z0-9_./?=&%-]{0,200}")


@dataclass
class IpCamera:
    """IP-камера, добавленная в приложении. Пароль наружу не отдаётся — только «задан»."""
    id: str
    name: str
    host: str
    port: int = 554
    path: str = "/11"
    user: str = ""
    password: str = ""

    @property
    def url(self) -> str:
        auth = ""
        if self.user:
            auth = quote(self.user, safe="") + (":" + quote(self.password, safe="") if self.password else "") + "@"
        return f"rtsp://{auth}{self.host}:{self.port}{self.path}"

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "host": self.host, "port": self.port, "path": self.path,
                "user": self.user, "password_set": bool(self.password)}

    @classmethod
    def clean(cls, data: dict, keep: "IpCamera | None" = None) -> "IpCamera":
        """Проверить то, что пришло из формы; пустой пароль при правке — оставить прежний."""
        name = " ".join(str(data.get("name", "")).split())[:40]
        host = str(data.get("host", "")).strip()
        path = str(data.get("path", "") or "/11").strip()
        if not path.startswith("/"):
            path = "/" + path
        try:
            port = int(data.get("port") or 554)
        except (TypeError, ValueError):
            port = 0
        if not name:
            raise CameraError("назовите камеру: «Двор», «Прихожая»")
        if not HOST_RE.fullmatch(host):
            raise CameraError("адрес камеры — IP или имя в сети, например 192.168.0.93")
        if not 1 <= port <= 65535:
            raise CameraError("порт — число от 1 до 65535 (у RTSP обычно 554)")
        if not PATH_RE.fullmatch(path):
            raise CameraError("путь потока — например /11 (основной) или /12 (облегчённый)")
        user = str(data.get("user", "")).strip()[:64]
        password = str(data.get("password", ""))[:128] or (keep.password if keep else "")
        return cls(keep.id if keep else f"ipc-{secrets.token_hex(4)}", name, host, port, path, user, password)


def rtsp_error(text: str) -> str:
    """Что ответил ffmpeg — человеческими словами."""
    low = text.lower()
    if "401" in low or "unauthorized" in low:
        return "камера не приняла логин или пароль"
    if "404" in low or "not found" in low:
        return "у камеры нет такого потока — проверьте путь (/11 или /12)"
    if "refused" in low:
        return "камера отказала в подключении — проверьте порт (обычно 554)"
    if "timed out" in low or "timeout" in low or "no route" in low or "unreachable" in low:
        return "камера не отвечает — проверьте адрес и что она в той же сети"
    return "не удалось получить кадр" + (f": {text.strip().splitlines()[-1][:120]}" if text.strip() else "")


async def probe(url: str, spawn=None, timeout: float = 15.0, width: int = 640) -> bytes:
    """Один кадр с камеры (JPEG не шире width) — превью в форме, кадр события, снимок."""
    spawn = spawn or asyncio.create_subprocess_exec
    try:
        proc = await spawn("ffmpeg", "-loglevel", "error", "-rtsp_transport", "tcp", "-timeout", "8000000", "-i", url,
                           "-an", "-frames:v", "1", "-vf", f"scale='min({width},iw)':-2", "-q:v", "3" if width > 640 else "5", "-f", "mjpeg", "-",
                           stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                           stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError as e:
        raise CameraError("на компьютере нет ffmpeg") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError as e:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise CameraError("камера не отвечает — проверьте адрес и что она в той же сети") from e
    if proc.returncode == 0 and out.startswith(SOI):
        return out
    raise CameraError(rtsp_error(err.decode(errors="replace").replace(url, "rtsp://…")))


def parse_ip_cameras(raw: str) -> dict[str, str]:
    """«Улица=rtsp://user:pass@192.168.0.93:554/11; Двор=rtsp://…» → {имя: адрес}; только rtsp/rtsps."""
    out: dict[str, str] = {}
    for part in re.split(r"[;\n]", raw or ""):
        name, _, url = part.partition("=")
        name, url = name.strip(), url.strip()
        if name and re.match(r"rtsps?://", url, re.I):
            out[name[:40]] = url
    return out


class Cameras:
    def __init__(self, state_file: Path, pc: PcCamera | None = None, events=None, clock=time.monotonic,
                 ip: dict[str, str] | None = None, spawn=None):
        self.state_file = state_file
        self.pc = pc
        # IP-камеры — всегда в списке: камера своя, смотреть всё равно может только владелец
        self.feeds: dict[str, Feed] = {}
        self.events = events                   # fn(dict) — в ленту событий (плашка «камеру ПК смотрят»)
        self._clock = clock
        self.sources: dict[str, Source] = {}
        self._tickets: dict[str, tuple[str, str, float]] = {}   # билет → (источник, кто смотрит, до)
        self._names: dict[str, str] = {}                        # id камер устройств → имя (для записи)
        self.on_register = None                                 # fn(id) — устройство подключилось (запись ждёт)
        self._next = 0
        self._spawn = spawn
        saved = self._load()
        self.pc_allowed = bool(saved.get("pc_allowed", False))
        self.record: set[str] = {str(x) for x in saved.get("record", []) if isinstance(x, str)}   # ПК и устройства
        self._sync_pc()
        for n, (name, url) in enumerate((ip or {}).items(), 1):     # из .env: только чтение
            self._add_source(f"ip-{n}", name, RtspCamera(url, spawn=spawn))
        self.ip: dict[str, IpCamera] = {}                            # из приложения: правятся там же
        for item in saved.get("ip", []):
            with contextlib.suppress(CameraError, TypeError, AttributeError):
                cam = IpCamera.clean(item)
                cam.id = str(item.get("id") or cam.id)
                self._put_ip(cam)

    # --- настройки ---------------------------------------------------------------------------------
    def _load(self) -> dict:
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        """Файл с паролями камер — только для владельца процесса (600), как data/settings.json."""
        data = {"pc_allowed": self.pc_allowed, "record": sorted(self.record),
                "ip": [{**c.public(), "password": c.password} for c in self.ip.values()]}
        with contextlib.suppress(OSError):
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False))
            tmp.chmod(0o600)
            tmp.replace(self.state_file)

    def allow_pc(self, on: bool) -> None:
        self.pc_allowed = bool(on)
        self._save()
        self._sync_pc()

    def _add_source(self, sid: str, name: str, feed) -> None:
        self.feeds[sid] = feed
        self.sources[sid] = Source(sid, name, "ip", feed=feed)

    def _drop_source(self, sid: str) -> None:
        self.feeds.pop(sid, None)
        src = self.sources.pop(sid, None)
        if src:
            for q in src.queues.values():
                end(q)                         # зрителям — конец потока; последний ушедший погасит ffmpeg

    def _put_ip(self, cam: IpCamera) -> None:
        self.ip[cam.id] = cam
        self._drop_source(cam.id)
        self._add_source(cam.id, cam.name, RtspCamera(cam.url, spawn=self._spawn))

    def save_ip(self, data: dict) -> IpCamera:
        """Добавить или поправить IP-камеру из приложения; действует сразу, без перезапуска ядра."""
        keep = self.ip.get(str(data.get("id", "")))
        cam = IpCamera.clean(data, keep)
        self._put_ip(cam)
        self._save()
        return cam

    def remove_ip(self, cam_id: str) -> bool:
        if cam_id not in self.ip:
            return False
        del self.ip[cam_id]
        self._drop_source(cam_id)
        self._save()
        return True

    def set_record(self, source_id: str, on: bool) -> None:
        """Писать ли камеру ПК или устройства (IP-камеры пишутся всегда)."""
        if source_id != "pc" and not re.fullmatch(r"dev-[A-Za-z0-9_-]{1,40}", source_id):
            raise CameraError("записывать можно вебкамеру ПК и камеры устройств")
        (self.record.add if on else self.record.discard)(source_id)
        self._save()

    def record_names(self) -> dict[str, str]:
        """Камеры для записи с последним известным именем (устройство может быть сейчас не в сети)."""
        names = dict(self._names)
        names.update({s.id: s.name for s in self.sources.values()})
        return {sid: names.get(sid, "Вебкамера компьютера" if sid == "pc" else "Устройство") for sid in self.record}

    async def follow(self, source_id: str, who: str = "запись"):
        """Кадры камеры по id, пока она есть; запись — постоянный «зритель» (на устройстве видна плашка)."""
        src = self.sources.get(source_id)
        if not src:
            return
        async for frame in self.watch(src, who):
            yield frame

    def test_url(self, data: dict) -> str:
        """Адрес для проверки из формы: пустой пароль при правке — прежний."""
        return IpCamera.clean(data, self.ip.get(str(data.get("id", "")))).url

    def _sync_pc(self) -> None:
        if self.pc and self.pc.present and self.pc_allowed:
            self.sources.setdefault("pc", Source("pc", "Вебкамера компьютера", "pc", feed=self.pc))
        elif "pc" in self.sources:
            src = self.sources.pop("pc")
            for q in src.queues.values():
                end(q)                         # зрителям — конец потока; последний ушедший погасит ffmpeg

    def listing(self) -> dict:
        return {"sources": [s.info() for s in self.sources.values()],
                "pc": {"present": bool(self.pc and self.pc.present), "allowed": self.pc_allowed},
                "ip": [c.public() for c in self.ip.values()], "record": sorted(self.record)}

    # --- устройства --------------------------------------------------------------------------------
    def register(self, device_id: str, name: str, on_viewers) -> Source:
        clean = re.sub(r"[^A-Za-z0-9_-]", "", device_id)[:40]
        if not clean:
            raise CameraError("нет id устройства")
        key = f"dev-{clean}"
        old = self.sources.get(key)
        src = Source(key, (name or "Устройство").strip()[:40], "device", on_viewers=on_viewers)
        if old:                                # то же устройство переподключилось — зрители остаются
            src.viewers, src.queues = old.viewers, old.queues
        self.sources[key] = src
        self._names[key] = src.name
        if self.on_register:
            self.on_register(key)
        return src

    def unregister(self, src: Source) -> None:
        if self.sources.get(src.id) is src:
            del self.sources[src.id]
            for q in src.queues.values():
                end(q)

    # --- зрители -----------------------------------------------------------------------------------
    def ticket(self, source_id: str, who: str) -> str:
        if source_id not in self.sources:
            raise CameraError("нет такой камеры или она выключена")
        now = self._clock()
        self._tickets = {k: v for k, v in self._tickets.items() if v[2] > now}
        t = secrets.token_urlsafe(18)
        self._tickets[t] = (source_id, who, now + TICKET_TTL)
        return t

    def redeem(self, ticket: str) -> tuple[Source, str]:
        got = self._tickets.pop(ticket, None)
        if not got or got[2] < self._clock():
            raise CameraError("ссылка на камеру устарела — откройте камеру заново")
        src = self.sources.get(got[0])
        if not src:
            raise CameraError("камера уже выключена")
        return src, got[1]

    async def watch(self, src: Source, who: str):
        """Кадры для одного зрителя, пока он смотрит. Первый зритель включает камеру, последний — гасит."""
        self._next += 1
        me = self._next
        q: asyncio.Queue = asyncio.Queue(maxsize=2)
        src.queues[me], src.viewers[me] = q, who
        if src.stop_task:
            src.stop_task.cancel()
            src.stop_task = None
        await self._changed(src)
        try:
            while (frame := await q.get()) is not None:
                yield frame
        finally:
            src.queues.pop(me, None)
            src.viewers.pop(me, None)
            if src.viewers:
                await self._changed(src)
            else:
                src.stop_task = asyncio.create_task(self._stop_later(src))

    async def _stop_later(self, src: Source) -> None:
        await asyncio.sleep(STOP_GRACE)
        if not src.viewers:
            await self._changed(src)

    async def _changed(self, src: Source) -> None:
        names = sorted(set(src.viewers.values()))
        feed = src.feed
        if feed:
            try:
                if names:
                    await feed.start(src.push)
                else:
                    await feed.stop()
            except CameraError as e:
                log.warning("камера %s: %s", src.name, e)
        if src.on_viewers:
            with contextlib.suppress(Exception):
                await src.on_viewers(names)
        if self.events:
            self.events({"type": "camera", "source": src.id, "name": src.name, "watching": names})

    def find(self, name: str) -> Source:
        """Камера по имени или id; пусто — единственная/первая IP-камера, иначе первая в списке."""
        name = (name or "").strip().lower()
        if not self.sources:
            raise CameraError("камер нет: IP-камеры задают в JARVIS_CAMERAS, остальные включают в приложении")
        if not name:
            return next((s for s in self.sources.values() if s.kind == "ip"), next(iter(self.sources.values())))
        for s in self.sources.values():
            if name in (s.id.lower(), s.name.lower()) or name in s.name.lower():
                return s
        raise CameraError(f"нет камеры «{name}»; есть: {', '.join(s.name for s in self.sources.values())}")

    async def snapshot(self, name: str, who: str = "ассистент", timeout: float = 12.0) -> tuple[Source, bytes]:
        """Один свежий кадр: камера включается на миг и гаснет, если её больше никто не смотрит."""
        src = self.find(name)
        gen = self.watch(src, who)
        try:
            # первые кадры с RTSP бывают серыми, пока не пришёл ключевой — берём третий, если успеет
            frame, got = None, 0
            loop = asyncio.get_running_loop()
            until = loop.time() + timeout
            while got < 3:
                left = until - loop.time()
                if left <= 0:
                    break
                try:
                    frame = await asyncio.wait_for(gen.__anext__(), left)
                except (TimeoutError, StopAsyncIteration):
                    break
                got += 1
            if frame is None:
                raise CameraError(f"камера «{src.name}» не прислала кадр за {timeout:.0f} с")
            return src, frame
        finally:
            await gen.aclose()

    def stop_watching(self, source_id: str) -> bool:
        """Устройство-камера нажало «Остановить»: всем зрителям — конец потока."""
        src = self.sources.get(source_id)
        if not src:
            return False
        for q in src.queues.values():
            end(q)
        return True


TOOL = {
    "name": "camera_look",
    "description": "Посмотреть на камеру: один свежий кадр с IP-камеры, вебкамеры ПК или камеры телефона/планшета "
                   "(если там разрешено). camera — имя камеры (пусто — IP-камера). Камера включается на миг; "
                   "на устройстве-камере видно, что смотрит ассистент.",
    "input_schema": {"type": "object", "properties": {"camera": {"type": "string"}}},
}


def mjpeg_part(frame: bytes) -> bytes:
    return (f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n".encode()
            + frame + b"\r\n")
