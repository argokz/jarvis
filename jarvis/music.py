"""Музыка: найти и включить на компьютере ядра (YouTube, Яндекс Музыка) или попросить Яндекс Станцию.

На компьютере играет `ffplay` без окна: только звук. Очередь, пауза и «дальше» — свои (класс Player),
поэтому ассистент может заставить музыку замолчать, пока слушает и отвечает, и продолжить с того же
места. Пауза — это остановка ffplay и новый запуск с нужной секунды: остановленный процесс сетевой
поток не удерживает.

Станции уходит одна команда «включи музыку …» через службу Home Assistant `media_player.play_media`.
Это единственное место, где ядро вызывает службу HA напрямую, а не инструмент Assist, поэтому текст
команды собирается здесь и всегда начинается со слов «включи музыку»: другую команду Алисе так не
передать.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import random
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

from . import pc

log = logging.getLogger("jarvis.music")

PLACES = ("pc", "tv", "both", "station")
SOURCES = ("youtube", "yandex")
SOURCE_NAMES = {"youtube": "YouTube", "yandex": "Яндекс Музыка"}
QUEUE = {"youtube": 5, "yandex": 20}  # сколько треков ставить в очередь по одному запросу
SEARCH_TIMEOUT = 20.0
FAIL_FAST = 3.0      # ffplay вышел с ошибкой раньше — поток не открылся
MAX_FAILS = 3        # столько треков подряд не открылось — дальше не пробуем
HOLD_MAX = 120.0     # музыка молчит ради ассистента не дольше: если о ней забыли, продолжит сама
TAIL = 5.0           # трек кончился раньше своей длины больше чем на столько — поток оборвался, а не доиграл
MAX_RESUMES = 3      # столько раз за трек продолжаем оборванный поток с того же места
# Яндекс рвёт соединение, которое читают в темпе звучания, примерно через 30 секунд; ffplay принимал
# обрыв за конец трека. С этими флагами он сам переподключается и докачивает с того же байта.
RECONNECT = ("-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1",
             "-reconnect_delay_max", "5")
STATION_TIMEOUT = 10.0
WAVE = "user:onyourwave"
WAVE_FROM = "radio-mobile-user-onyourwave-default"   # откуда запущена волна — так её подписывает и сам Яндекс
# Запросы после words(): какие из них — «Моя волна», лайки и личные плейлисты из ленты Яндекса
WAVE_QUERIES = {"", "волна", "волну", "моя волна", "мою волну", "моя волна яндекса", "мою волну яндекса",
                "волна яндекса", "волну яндекса", "яндекс волна", "яндекс волну", "моя радиоволна"}
LIKE_QUERIES = {"любимое", "мое любимое", "мне нравится", "мои лайки", "лайкнутые", "понравившиеся",
                "любимые", "мои любимые", "любимые треки", "мои любимые треки", "любимые песни",
                "мои любимые песни", "моя музыка", "мою музыку", "мои треки", "моя коллекция", "мою коллекцию"}
DAILY = {"плейлист дня": "playlistOfTheDay", "мой плейлист дня": "playlistOfTheDay",
         "дежавю": "neverHeard", "плейлист дежавю": "neverHeard",
         "премьера": "recentTracks", "плейлист премьера": "recentTracks",
         "тайник": "missedLikes", "плейлист тайник": "missedLikes"}


class MusicError(Exception):
    pass


@dataclass
class Track:
    title: str
    artist: str = ""
    duration: float | None = None  # секунды; None — прямой эфир, перемотки нет
    source: str = ""
    ref: str = ""                  # id видео или трека: по нему источник выдаёт адрес потока
    url: str = ""                  # адрес потока; живёт недолго, запрашивается перед воспроизведением
    cover: str = ""                # обложка для приложения (Яндекс), https://…

    @property
    def label(self) -> str:
        return f"{self.artist} — {self.title}" if self.artist else self.title


def spoken(label: str) -> str:
    """Название для озвучки: без скобок и хвостов; длинное (обычно английское с YouTube) не читаем вовсе."""
    short = re.split(r"\s*[(\[|/]", label)[0].strip(" -—:.")
    return f"Включаю: {short}." if short and len(short) <= 60 else "Включаю музыку."


def words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower().replace("ё", "е")))


# --- источники ------------------------------------------------------------------------------

class YouTube:
    """Поиск и звуковой поток через yt-dlp. Аккаунт не нужен."""

    name = "youtube"

    def __init__(self, run=pc._run, ytdlp=pc.find_ytdlp):
        self._run, self._ytdlp = run, ytdlp

    @property
    def available(self) -> bool:
        return bool(self._ytdlp())

    async def _call(self, *args: str) -> str:
        binary = self._ytdlp()
        if not binary:
            raise MusicError("не найдена программа yt-dlp")
        try:
            return await self._run(binary, "--no-warnings", *args, timeout=SEARCH_TIMEOUT)
        except pc.PCError as e:
            raise MusicError(f"YouTube не ответил: {e}") from e

    async def search(self, query: str, limit: int) -> list[Track]:
        if not query:
            raise MusicError("что включить? Нужен исполнитель, песня или жанр")
        out = await self._call("--flat-playlist", "--print", "%(id)s\t%(title)s\t%(duration)s", f"ytsearch{limit}:{query}")
        tracks = []
        for line in out.splitlines():
            found = re.fullmatch(r"([\w-]{11})\t([^\t]*)\t([^\t]*)", line)
            if found:
                secs = float(found[3]) if re.fullmatch(r"\d+(\.\d+)?", found[3]) else None
                tracks.append(Track(found[2].strip() or "без названия", duration=secs, source=self.name, ref=found[1]))
        return tracks

    async def resolve(self, track: Track) -> str:
        out = await self._call("-f", "bestaudio[ext=m4a]/bestaudio", "-g", "https://www.youtube.com/watch?v=" + track.ref)
        url = next((line for line in out.splitlines() if line.startswith("http")), "")
        if not url:
            raise MusicError(f"YouTube не дал звук для «{track.title}»")
        return url


class Yandex:
    """Яндекс Музыка через неофициальную библиотеку yandex-music: нужен токен аккаунта с подпиской."""

    name = "yandex"

    def __init__(self, token: str, factory=None):
        self.token, self._factory, self._client = token, factory, None
        self._batch, self._wave = None, []   # текущая порция «Моей волны»: её id и треки
        self._station = WAVE                 # какую волну продолжает more(): «Моя волна», настроение, по треку…

    def endless(self, query: str) -> bool:
        """Волна не кончается: когда заиграл последний трек очереди, more() подгружает следующую порцию."""
        return words(query) in WAVE_QUERIES

    @property
    def available(self) -> bool:
        return bool(self.token)

    async def client(self):
        if self._client is None:
            if self._factory is None:
                from yandex_music import ClientAsync

                self._factory = ClientAsync
            self._client = await self._factory(self.token).init()
        return self._client

    def _track(self, t) -> Track | None:
        if t is None or getattr(t, "available", True) is False:
            return None
        ms = getattr(t, "duration_ms", None)
        uri = getattr(t, "cover_uri", None)
        return Track(t.title or "без названия", ", ".join(a.name for a in (t.artists or []) if a.name),
                     ms / 1000 if ms else None, self.name, str(t.track_id),
                     cover=f"https://{uri.replace('%%', '200x200')}" if isinstance(uri, str) and uri else "")

    async def _found(self, client, query: str) -> list:
        """Что играть по запросу: «моя волна», «любимое» либо лучший результат поиска и то, что с ним связано."""
        q = words(query)
        if q in WAVE_QUERIES:
            return await self._start_station(client, WAVE)
        if q in LIKE_QUERIES:
            likes = await client.users_likes_tracks()
            found = await client.tracks([t.track_id for t in likes.tracks[:QUEUE[self.name] * 2]])
            # в лайках бывают главы аудиокниг и выпуски подкастов — это не музыка
            return [t for t in found if getattr(t, "type", None) in (None, "music")][:QUEUE[self.name]]
        if q in DAILY:
            with contextlib.suppress(Exception):   # ленты нет — ищем как обычный запрос
                feed = await client.feed()
                mine = next((p.data for p in feed.generated_playlists if p.type == DAILY[q]), None)
                if mine is not None:
                    shorts = (mine.tracks or await mine.fetch_tracks_async())[:QUEUE[self.name]]
                    return await client.tracks([t.track_id for t in shorts])
        res = await client.search(query)
        best, tracks = (res.best, res.tracks.results if res.tracks else []) if res else (None, [])
        kind, item = (best.type, best.result) if best else ("", None)
        if kind == "artist":
            return (await client.artists_tracks(item.id, page_size=QUEUE[self.name])).tracks
        if kind == "album":
            album = await client.albums_with_tracks(item.id)
            return [t for volume in album.volumes or [] for t in volume]
        if kind == "playlist":
            shorts = (await item.fetch_tracks_async())[:QUEUE[self.name]]
            return await client.tracks([s.track_id for s in shorts])
        if kind == "track":
            return [item, *(t for t in tracks if t.track_id != item.track_id)]
        return tracks

    async def _start_station(self, client, station: str) -> list:
        res = await client.rotor_station_tracks(station)
        self._station, self._batch = station, getattr(res, "batch_id", None)
        with contextlib.suppress(Exception):   # отметка «волну включили» — для рекомендаций, не обязательна
            await client.rotor_station_feedback_radio_started(
                station=station, from_=WAVE_FROM if station == WAVE else "mobile-radio-" + station.replace(":", "_"),
                batch_id=self._batch)
        self._wave = [s.track for s in res.sequence]
        return self._wave

    async def station(self, station: str) -> list[Track]:
        """Волна по настроению, занятию, жанру или треку (station вида «mood:calm», «track:123»): без конца, через more()."""
        try:
            found = await self._start_station(await self.client(), station)
        except Exception as e:
            log.warning("Яндекс Музыка, волна %s: %r", station, e)
            raise MusicError(f"Яндекс Музыка не дала волну: {str(e)[:150] or type(e).__name__}") from e
        return [t for t in map(self._track, found) if t]

    async def search(self, query: str, limit: int) -> list[Track]:
        try:
            found = await self._found(await self.client(), query)
        except MusicError:
            raise
        except Exception as e:  # библиотека неофициальная: сеть, токен, перемены у Яндекса
            log.warning("Яндекс Музыка: %r", e)
            raise MusicError(f"Яндекс Музыка не ответила: {str(e)[:150] or type(e).__name__}") from e
        return [t for t in map(self._track, found[:limit * 2]) if t][:limit]

    async def more(self, last: Track) -> list[Track]:
        """Следующая порция «Моей волны». Без отметок «трек начат» Яндекс повторяет почти ту же порцию."""
        try:
            client = await self.client()
            for t in self._wave:
                with contextlib.suppress(Exception):
                    await client.rotor_station_feedback_track_started(station=self._station, track_id=t.track_id,
                                                                      batch_id=self._batch)
            res = await client.rotor_station_tracks(self._station, queue=last.ref)
        except Exception as e:
            log.warning("Яндекс Музыка, волна: %r", e)
            raise MusicError(f"Яндекс Музыка не дала продолжение волны: {str(e)[:150] or type(e).__name__}") from e
        self._batch = getattr(res, "batch_id", None)
        self._wave = [s.track for s in res.sequence]
        return [t for t in map(self._track, self._wave) if t]

    async def resolve(self, track: Track) -> str:
        try:
            infos = await (await self.client()).tracks_download_info(track.ref)
            mp3 = [i for i in infos if i.codec == "mp3"] or infos
            return await max(mp3, key=lambda i: i.bitrate_in_kbps or 0).get_direct_link_async()
        except Exception as e:
            log.warning("Яндекс Музыка: %r", e)
            raise MusicError(f"Яндекс Музыка не отдала трек «{track.label}»") from e


def mmss(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


# --- проигрыватель --------------------------------------------------------------------------

def gain(level: int) -> int:
    """Проценты, как в микшере PipeWire (шкала кубическая), → линейная громкость ffplay 0–100."""
    return 0 if level <= 0 else max(1, round(100 * (min(level, 100) / 100) ** 3))


async def ffplay(url: str, offset: float, volume: int = 100):
    args = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error", *(RECONNECT if url.startswith("http") else ()),
            *(["-ss", f"{offset:.1f}"] if offset > 0 else []),
            *(["-volume", str(volume)] if volume < 100 else [])]
    env = {**os.environ, "SDL_APP_NAME": "Jarvis — музыка"}  # так поток подписан в микшере
    try:
        return await asyncio.create_subprocess_exec(*args, url, stdin=asyncio.subprocess.DEVNULL, env=env,
                                                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    except FileNotFoundError as e:
        raise MusicError("не найдена программа ffplay") from e


class Player:
    """Очередь треков и один процесс ffplay. state: stopped, playing или paused."""

    def __init__(self, resolve, spawn=ffplay, clock=time.monotonic, level_file: Path | None = None):
        self._resolve, self._spawn, self.clock = resolve, spawn, clock
        # Своя громкость музыки, отдельно от общей: голос ассистента остаётся громче. Хранится в файле,
        # потому что меняют её голосом, а в это время музыка стоит и её потока в микшере нет.
        self.level, self.muted = 100, False
        self._level_file = level_file
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            saved = json.loads(level_file.read_text()) if level_file else {}
            self.level = max(0, min(100, int(saved.get("level", 100))))
            self.muted = bool(saved.get("muted", False))
        self.queue: list[Track] = []
        self.index = 0
        self.state = "stopped"
        self.offset = 0.0                    # с какой секунды трека продолжать
        self.error = ""
        self._started: float | None = None   # когда запущен ffplay
        self._proc = None
        self._gen = 0                        # растёт при каждом вмешательстве: старая задача видит это и выходит
        self._task: asyncio.Task | None = None
        self._warm: asyncio.Task | None = None   # адрес потока запрашивается заранее, пока ассистент говорит
        self._held = False                   # молчим ради ассистента; release() продолжит
        self._more = None                    # откуда брать продолжение очереди (волна); None — очередь конечна
        self._growing: asyncio.Task | None = None
        self._hold_timer: asyncio.TimerHandle | None = None
        self.repeat = "off"                  # off | all — очередь по кругу | one — трек по кругу
        self.state_file: Path | None = None  # очередь и место в треке — на диске: перезапуск ядра их не теряет
        self.now = ""                        # что включено: «Моя волна», плейлист — заголовок в приложении
        self._wall: float | None = None      # когда (по часам) пошёл текущий кусок трека — для восстановления
        self.outputs: set[str] = {"pc"}      # где звучит: pc, tv, station, dev:<id устройства> — сколько угодно сразу
        self.sinks: dict = {}                # выходы кроме компьютера: tv → TvOut, station → StationOut
        self.devices = None                  # () -> {id: имя} — устройства с открытым приложением (задаёт ядро)
        self.device_sink = None              # (id, имя) -> DeviceOut

    # --- память: что играло ----------------------------------------------------------------------
    def save(self) -> None:
        if self.state_file is None:
            return
        data = {"queue": [{k: v for k, v in asdict(t).items() if k != "url"} for t in self.queue[-300:]],
                "index": self.index, "offset": round(self.offset, 1), "state": self.state, "now": self.now,
                "wall": self._wall if self.state == "playing" else None, "repeat": self.repeat,
                "outputs": sorted(self.outputs), "endless": self._more is not None}
        with contextlib.suppress(OSError):
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False))
            tmp.replace(self.state_file)

    def restore(self, more=None) -> bool:
        """После перезапуска: та же очередь, тот же трек и секунда — на паузе. «Играть» продолжит."""
        if self.state_file is None:
            return False
        try:
            data = json.loads(self.state_file.read_text())
            queue = [Track(**{k: v for k, v in t.items() if k in Track.__dataclass_fields__}) for t in data["queue"]]
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if not queue or data.get("state") == "stopped":
            return False
        index = max(0, min(int(data.get("index", 0)), len(queue) - 1))
        offset = float(data.get("offset") or 0.0)
        if data.get("state") == "playing" and data.get("wall"):
            offset += max(0.0, time.time() - float(data["wall"]))    # играло до самого перезапуска
        dur = queue[index].duration
        if dur and offset >= dur - 5:
            index, offset = (index + 1, 0.0) if index + 1 < len(queue) else (index, 0.0)
        self.queue, self.index, self.offset, self.state = queue, index, offset, "paused"
        self.now = str(data.get("now") or "")
        self.repeat = data.get("repeat") if data.get("repeat") in ("off", "all", "one") else "off"
        self._more = more if data.get("endless") else None
        outs = {o for o in data.get("outputs") or [] if o == "pc" or o in self.sinks}
        self.outputs = outs or {"pc"}
        return True

    # --- выходы ---------------------------------------------------------------------------------
    @property
    def tv_out(self):
        return self.sinks.get("tv")

    @tv_out.setter
    def tv_out(self, value) -> None:
        if value is None:
            self.sinks.pop("tv", None)
        else:
            self.sinks["tv"] = value

    @property
    def output(self) -> str:
        """Прежнее имя для одного выхода: pc, tv, both (компьютер и ТВ) или список через запятую."""
        o = self.outputs
        if o == {"pc", "tv"}:
            return "both"
        return next(iter(o)) if len(o) == 1 else ",".join(sorted(o))

    def _sink(self, name: str):
        if name.startswith("dev:"):
            dev = name[4:]
            names = self.devices() if self.devices else {}
            if self.device_sink is None or dev not in names:
                return None
            sink = self.sinks.get(name)
            if sink is None:
                sink = self.sinks[name] = self.device_sink(dev, names[dev])
            return sink
        return self.sinks.get(name)

    def set_outputs(self, names) -> set[str]:
        """Где звучит: любые из pc, tv, station, dev:<id>. Играющий трек переезжает туда с того же места."""
        wanted = {str(n).strip() for n in names if str(n).strip()}
        if not wanted:
            raise MusicError("выберите хотя бы одно место, где играть")
        for name in wanted:
            if name == "pc":
                continue
            if name == "tv" and "tv" not in self.sinks:
                raise MusicError("телевизор не подключён по ADB — музыку на него вывести нельзя")
            if name == "station" and "station" not in self.sinks:
                raise MusicError("Яндекс Станция не подключена")
            if name.startswith("dev:") and self._sink(name) is None:
                raise MusicError("этого устройства нет на связи — откройте на нём приложение Jarvis")
            if name not in ("tv", "station") and not name.startswith("dev:"):
                raise MusicError(f"не знаю, где это: {name}")
        if wanted == self.outputs:
            return wanted
        self.outputs = wanted
        if self.state == "playing":
            self._keep_position()
            self._launch()
        return wanted

    @property
    def active(self) -> bool:
        return self.state != "stopped"

    @property
    def current(self) -> Track | None:
        return self.queue[self.index] if self.active and self.index < len(self.queue) else None

    def _halt(self) -> None:
        self._gen += 1
        proc, self._proc, self._started = self._proc, None, None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()

    def _keep_position(self) -> None:
        if self._started is not None:
            self.offset += self.clock() - self._started

    def _launch(self) -> None:
        self.state = "playing"
        self._halt()
        self._wall = time.time()
        self.save()
        loop = asyncio.get_running_loop()
        if self._held:  # заиграет, когда ассистент договорит; адрес потока к тому времени уже будет
            self._warm = loop.create_task(self._prefetch(self.queue[self.index]))
        else:
            self._task = loop.create_task(self._play(self._gen))

    async def _prefetch(self, track: Track) -> None:
        if not track.url:
            with contextlib.suppress(MusicError):
                track.url = await self._resolve(track)

    async def _play(self, gen: int) -> None:
        try:
            await self._loop(gen)
        except Exception:  # неожиданный сбой не должен оставить «играет» навсегда
            log.exception("музыка: проигрыватель остановлен из-за ошибки")
            if gen == self._gen:
                self.state = "stopped"

    async def _loop(self, gen: int) -> None:
        fails, retried, resumes = 0, False, 0
        while gen == self._gen:
            track = self.queue[self.index]
            if self._more is not None and self.index + 1 >= len(self.queue) and self._growing is None:
                # заиграл последний трек — следующую порцию просим сейчас, чтобы «дальше» было куда
                self._growing = asyncio.get_running_loop().create_task(self._grow(self._more))
            code, played, problem = 1, 0.0, ""
            try:
                if self._warm is not None:
                    warm, self._warm = self._warm, None
                    with contextlib.suppress(Exception):
                        await warm
                if not track.url:
                    track.url = await self._resolve(track)
                if gen != self._gen:
                    return
                g = 0 if self.muted else gain(self.level)
                start = self.offset if track.duration else 0.0
                outs, failed = [], None
                for name in sorted(self.outputs - {"pc"}):
                    sink = self._sink(name)
                    if sink is None:
                        continue
                    try:
                        outs.append(await sink.start(track.url, start, track.duration, track=track))
                    except (MusicError, OSError) as e:      # один выход не смог — остальные играют
                        log.warning("музыка: выход %s: %s", name, e)
                        failed = e
                if "pc" in self.outputs:
                    outs.insert(0, await self._spawn(track.url, start, **({"volume": g} if g < 100 else {})))
                if not outs:
                    raise failed or MusicError("ни одного места, где играть")
                if len(outs) == 1:
                    proc = outs[0]
                else:
                    from .music_tv import MultiProc
                    proc = MultiProc(*outs)
                if gen != self._gen:  # пока запускался, всё поменялось
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    return
                self._proc, self._started = proc, self.clock()
                code = await proc.wait()
                if gen != self._gen:
                    return            # остановили мы сами: пауза, другой трек, стоп
                played = self.clock() - self._started
            except (MusicError, OSError) as e:
                log.warning("музыка: %s", e)
                problem, retried = str(e), True  # адреса или программы нет вовсе — повторять нечего
            self._proc, self._started = None, None
            reached = self.offset + played
            if (played >= FAIL_FAST and track.duration and reached < track.duration - TAIL
                    and resumes < MAX_RESUMES):
                # ffplay вышел посреди трека, хоть и с кодом 0: поток оборвался. Свежий адрес — и дальше
                log.warning("музыка: поток «%s» оборвался на %.0f с из %.0f, продолжаем", track.label,
                            reached, track.duration)
                self.offset, track.url, resumes, retried = reached, "", resumes + 1, False
                continue
            if code != 0 and played < FAIL_FAST:
                if not retried:       # адрес потока мог устареть: один раз запрашиваем заново
                    track.url, retried = "", True
                    continue
                fails += 1
                self.error = problem or f"не удалось проиграть «{track.label}»"
            else:
                fails = 0
            retried, resumes, self.offset = False, 0, 0.0
            if self.repeat == "one" and fails == 0:
                continue
            if self.index + 1 >= len(self.queue) and self._growing is not None:
                with contextlib.suppress(Exception):
                    await self._growing
                if gen != self._gen:
                    return
            if self.index + 1 >= len(self.queue) and self.repeat == "all" and self._more is None and fails < MAX_FAILS:
                self.index = 0
                continue
            if self.index + 1 >= len(self.queue) or fails >= MAX_FAILS:
                self.state = "stopped"
                self.save()
                return
            self.index += 1
            self._wall = time.time()
            self.save()

    # --- управление -------------------------------------------------------------------------
    async def _grow(self, more) -> None:
        try:
            fresh = await more(self.queue[-1])
            if more is self._more:          # пока ждали, могли включить другое
                recent = {t.ref for t in self.queue[-50:]}
                self.queue += [t for t in fresh if t.ref not in recent]
        except Exception as e:
            log.warning("музыка: продолжение очереди: %s", e)
        finally:
            if more is self._more:
                self._growing = None

    async def _after_growth(self, gen: int) -> None:
        if self._growing is None:
            self._growing = asyncio.get_running_loop().create_task(self._grow(self._more))
        with contextlib.suppress(Exception):
            await self._growing
        if gen != self._gen:
            return
        if self.index + 1 < len(self.queue):
            self.index += 1
            self._launch()
        else:
            self.error = "волна не дала новых треков"
            self.state = "stopped"

    def play(self, tracks: list[Track], more=None) -> None:
        """more(последний трек) → следующие треки: очередь без конца, как «Моя волна»."""
        self.queue, self.index, self.offset, self.error = list(tracks), 0, 0.0, ""
        self._more, self._growing = more, None
        self._launch()

    # --- очередь, как в приложении Яндекс Музыки ---------------------------------------------
    def jump(self, index: int) -> str:
        """Включить трек очереди по номеру (с нуля)."""
        if not 0 <= index < len(self.queue):
            raise MusicError("такого трека в очереди нет")
        self.index, self.offset, self.error = index, 0.0, ""
        self._launch()
        return "Играет: " + self.queue[index].label

    def add(self, tracks: list[Track], next_: bool = False) -> str:
        """Добавить в очередь: сразу после текущего («играть следующим») или в конец. Пусто — просто играть."""
        if not tracks:
            raise MusicError("нечего добавить")
        if not self.active:
            self.play(tracks)
            return "Играет: " + tracks[0].label
        at = self.index + 1 if next_ else len(self.queue)
        self.queue[at:at] = tracks
        self.save()
        what = tracks[0].label if len(tracks) == 1 else f"{len(tracks)} треков"
        return ("Следующим: " if next_ else "В очереди: ") + what

    def remove(self, index: int) -> str:
        if not 0 <= index < len(self.queue):
            raise MusicError("такого трека в очереди нет")
        if index == self.index and self.active:
            if index + 1 >= len(self.queue):
                self.stop()
                return "Очередь кончилась, музыка остановлена."
            del self.queue[index]
            self.offset = 0.0
            self._launch()
            return "Убрал, играет: " + self.queue[self.index].label
        gone = self.queue.pop(index)
        if index < self.index:
            self.index -= 1
        self.save()
        return "Убрал: " + gone.label

    def shuffle(self) -> str:
        """Перемешать то, что после текущего трека."""
        rest = self.queue[self.index + 1:]
        random.shuffle(rest)
        self.queue[self.index + 1:] = rest
        self.save()
        return "Перемешал очередь."

    def set_repeat(self, mode: str) -> str:
        if mode not in ("off", "all", "one"):
            raise MusicError("повтор: off, all или one")
        self.repeat = mode
        self.save()
        return {"off": "Без повтора.", "all": "Повтор очереди.", "one": "Повтор трека."}[mode]

    def set_output(self, output: str) -> str:
        """Прежний выбор одного места: pc, tv, both (компьютер и ТВ), station, dev:<id>."""
        names = {"both": ["pc", "tv"]}.get(output) or [n for n in str(output).split(",")]
        self.set_outputs(names)
        return self.output

    def stop(self) -> None:
        self._more, self._growing = None, None
        self._halt()
        self.state, self.queue, self.index, self.offset = "stopped", [], 0, 0.0
        self.save()

    def status(self) -> str:
        track = self.current
        if track is None:
            return "Музыка не играет." + (f" Последняя ошибка: {self.error}." if self.error else "")
        place = f" ({self.index + 1} из {len(self.queue)})" if len(self.queue) > 1 else ""
        return ("Играет: " if self.state == "playing" else "На паузе: ") + track.label + place

    def control(self, action: str, seconds: float | None = None) -> str:
        """pause, play, toggle, next, previous, stop, restart — трек сначала, seek — на seconds секунд
        вперёд (меньше нуля — назад). Для активного проигрывателя."""
        if action == "toggle":
            action = "pause" if self.state == "playing" else "play"
        if action == "stop":
            self.stop()
            return "Музыка остановлена."
        if not self.active:
            return "Музыка не играет."
        if action == "pause":
            if self.state == "playing":
                self._keep_position()
                self._halt()
                self.state = "paused"
                self.save()
            return "Пауза: " + self.current.label
        if action == "play":
            if self.state == "paused":
                self._launch()
            return "Играет: " + self.current.label
        if action in ("seek", "restart"):
            return self._seek(action, seconds)
        step = {"next": 1, "previous": -1}.get(action)
        if step is None:
            raise MusicError(f"неизвестное действие: {action}")
        if self.index + step >= len(self.queue):
            if self._more is not None:   # волна: новая порция ещё в пути — играем, как только придёт
                self._halt()
                self.state, self.offset = "playing", 0.0
                self._task = asyncio.get_running_loop().create_task(self._after_growth(self._gen))
                return "Подбираю, что дальше."
            self.stop()
            return "Это был последний трек в очереди, музыка остановлена."
        self.index, self.offset = max(0, self.index + step), 0.0
        self._launch()
        return "Играет: " + self.current.label

    def _seek(self, action: str, seconds: float | None) -> str:
        track = self.current
        if action == "seek":
            if not seconds:
                raise MusicError("на сколько перемотать: нужно seconds, меньше нуля — назад")
            if not track.duration:
                return "Это прямой эфир, его не перемотать."
        if self.state == "playing":
            self._keep_position()
        where = 0.0 if action == "restart" else max(0.0, self.offset + float(seconds))
        if track.duration and where >= track.duration - 1:   # дальше конца — следующий трек
            return self.control("next")
        self.offset = where
        if self.state == "playing":
            self._launch()       # ffplay заново с нужной секунды; пока ассистент говорит — после него
        what = "сначала" if action == "restart" else f"с {mmss(where)}"
        return ("Играет " if self.state == "playing" else "На паузе, продолжит ") + f"{what}: {track.label}"

    # --- тишина ради ассистента -------------------------------------------------------------
    def set_level(self, level: int | None = None, muted: bool | None = None) -> None:
        """Новая громкость музыки. Если музыка звучит прямо сейчас — перезапуск с того же места."""
        if level is not None:
            self.level = max(0, min(100, int(level)))
        if muted is not None:
            self.muted = muted
        if self._level_file:
            with contextlib.suppress(OSError):
                self._level_file.parent.mkdir(parents=True, exist_ok=True)
                self._level_file.write_text(json.dumps({"level": self.level, "muted": self.muted}))
        if self.state == "playing" and not self._held and self._proc is not None:
            self._keep_position()
            self._launch()

    def describe_level(self) -> str:
        return f"{self.level}%" + (", без звука" if self.muted else "")

    def hold(self, limit: float = HOLD_MAX) -> None:
        """Замолчать, пока ассистент слушает и говорит. Включённое в это время заиграет после release()."""
        if self._hold_timer:
            self._hold_timer.cancel()
        self._hold_timer = asyncio.get_running_loop().call_later(limit, self.release)
        if self._held:
            return
        self._held = True
        if self.state == "playing":
            self._keep_position()
            self._halt()
            log.info("музыка: тише ради ассистента, «%s» с %.0f с", self.current.label, self.offset)

    def release(self) -> None:
        if self._hold_timer:
            self._hold_timer.cancel()
            self._hold_timer = None
        if self._held:
            self._held = False
            if self.state == "playing":
                log.info("музыка: продолжаю «%s» с %.0f с", self.current.label, self.offset)
                self._launch()
            else:
                log.info("музыка: ассистент договорил, музыка не играет (%s)", self.state)


# --- Яндекс Станция -------------------------------------------------------------------------

class Station:
    """Команда «включи музыку …» Яндекс Станции через Home Assistant (интеграция YandexStation)."""

    def __init__(self, url: str, token: str, entity: str = "", client: httpx.AsyncClient | None = None):
        self.url, self.token, self.entity = url.rstrip("/"), token, entity
        self.available = bool(url and token)
        self._client = client or httpx.AsyncClient()

    async def _request(self, method: str, path: str, **kw):
        try:
            r = await self._client.request(method, self.url + path, timeout=STATION_TIMEOUT,
                                           headers={"Authorization": f"Bearer {self.token}"}, **kw)
        except httpx.HTTPError as e:
            raise MusicError(f"Home Assistant недоступен: {e}") from e
        if r.status_code >= 300:
            raise MusicError(f"Home Assistant вернул {r.status_code}")
        return r.json()

    async def find(self) -> str:
        """Плеер Станции: из JARVIS_STATION_ENTITY либо первый media_player.yandex_station_*."""
        if not self.entity:
            states = await self._request("GET", "/api/states")
            self.entity = next((s["entity_id"] for s in states
                                if str(s.get("entity_id", "")).startswith("media_player.yandex_station")), "")
            if not self.entity:
                raise MusicError("в Home Assistant нет Яндекс Станции (media_player.yandex_station_…)")
        return self.entity

    @staticmethod
    def command(query: str) -> str:
        """Только музыка: знаки убираются, а начало фиксировано — «включи свет» так не передать."""
        q = words(query)[:100].strip()
        if q in ("волна", "моя волна", "мою волну"):
            return "включи мою волну"
        return f"включи музыку {q}" if q else "включи музыку"

    async def play(self, query: str) -> str:
        command = self.command(query)
        await self._request("POST", "/api/services/media_player/play_media", json={
            "entity_id": await self.find(), "media_content_id": command, "media_content_type": "command"})
        return command

    SERVICES = {
        "play": "media_play", "pause": "media_pause", "toggle": "media_play_pause", "next": "media_next_track",
        "previous": "media_previous_track", "stop": "media_stop", "vol_up": "volume_up", "vol_down": "volume_down",
    }
    SAID = {
        "play": "Станция: продолжаю.", "pause": "Станция: пауза.", "toggle": "Станция: пауза/продолжить.",
        "next": "Станция: следующий трек.", "previous": "Станция: предыдущий трек.", "stop": "Станция: остановлено.",
        "vol_up": "Станция: громче.", "vol_down": "Станция: тише.",
    }

    async def state(self) -> dict:
        """Состояние плеера Станции из Home Assistant: state и attributes (media_title, media_artist…)."""
        return await self._request("GET", f"/api/states/{await self.find()}") or {}

    async def control(self, action: str) -> str:
        service = self.SERVICES.get(action)
        if service is None:
            raise MusicError(f"неизвестное действие: {action}")
        await self._request("POST", f"/api/services/media_player/{service}", json={"entity_id": await self.find()})
        return self.SAID[action]


# --- всё вместе -----------------------------------------------------------------------------

class Music:
    def __init__(self, sources=(), station: Station | None = None, default: str = "", spawn=ffplay,
                 clock=time.monotonic, level_file: Path | None = None):
        self.sources = {s.name: s for s in sources if s.available}
        self.station = station if station is not None and station.available else None
        self.default = default if default in self.sources else next(iter(self.sources), "")
        self.player = Player(self._resolve, spawn, clock, level_file)
        if level_file is not None:
            self.player.state_file = level_file.with_name("music_queue.json")

    def restore(self) -> bool:
        """Вернуть очередь после перезапуска; «Моя волна» снова бесконечная."""
        y = self.sources.get("yandex")
        return self.player.restore(getattr(y, "more", None))

    @property
    def available(self) -> bool:
        return bool(self.sources or self.station)

    async def _resolve(self, track: Track) -> str:
        return await self.sources[track.source].resolve(track)

    def tool(self) -> dict:
        """Описание инструмента music_play под то, что подключено на этой машине."""
        text = ("Включить музыку. query — что включить: исполнитель, песня, альбом, жанр или настроение, "
                "словами пользователя.")
        props: dict = {"query": {"type": "string"}}
        places = ["pc"] + (["tv"] if self.player.tv_out is not None else []) + (["station"] if self.station else [])
        if self.sources and (len(places) > 1 or self.player.devices):
            text += (" where — где играть, через запятую, если мест несколько (играют одновременно): pc — компьютер"
                     + (", tv — телевизор" if "tv" in places else "")
                     + (", station — Яндекс Станция" if self.station else "")
                     + (", имя устройства с приложением — «планшет», «телефон»" if self.player.devices else "")
                     + "; без where — там же, где играло.")
            props["where"] = {"type": "string"}
        elif self.station:
            text += " Музыка играет на Яндекс Станции."
        if len(self.sources) > 1:
            text += (f" source: {', '.join(f'{n} — {SOURCE_NAMES[n]}' for n in self.sources)}; по умолчанию "
                     f"{self.default}, другой — только если пользователь его назвал.")
            props["source"] = {"type": "string", "enum": list(self.sources)}
        if "yandex" in self.sources:
            text += (" Яндекс Музыка знает запросы «моя волна» (играет без конца), «моё любимое», "
                     "«плейлист дня», «дежавю», «премьера», «тайник» — передавай их так, без лишних слов.")
        return {"name": "music_play", "description": text,
                "input_schema": {"type": "object", "properties": props, "required": ["query"]}}

    def places(self, where: str) -> set[str]:
        """«pc, tv», «both», «планшет, станция» → {pc, tv, dev:<id>, station}."""
        out: set[str] = set()
        devices = self.player.devices() if self.player.devices else {}
        for raw in re.split(r"[,;]|\bи\b", where.lower()):
            w = raw.strip()
            if not w:
                continue
            if w == "both":
                out |= {"pc", "tv"}
            elif w in ("pc", "tv", "station") or w.startswith("dev:"):
                out.add(w)
            elif re.search(r"компьют|\bпк\b|ноут", w):
                out.add("pc")
            elif re.search(r"телев|\bтв\b", w):
                out.add("tv")
            elif re.search(r"станц|алис|колонк", w):
                out.add("station")
            else:
                stem = re.sub(r"(е|у|ом|а)$", "", w.removeprefix("на ").strip())
                hit = [d for d, n in devices.items() if stem and stem in n.lower()]
                if not hit:
                    raise MusicError(f"не знаю, где это: «{w}». Устройство должно быть на связи с открытым приложением")
                out.add(f"dev:{hit[0]}")
        return out or {"pc"}

    async def play(self, args: dict, channel: str = "") -> str:
        """Найти и включить. Возвращает фразу, которую остаётся произнести."""
        query = " ".join(str(args.get("query") or "").split())[:200]
        where = str(args.get("where") or "").strip() or (self.player.output if self.sources else "station")
        name = args.get("source") or self.default
        if where == "station" and (not self.sources or "station" not in self.player.sinks or name != "yandex"):
            if self.station is None:
                raise MusicError("Яндекс Станция не подключена")
            command = await self.station.play(query)       # Алиса ищет и играет сама
            return f"Попросил Станцию: «{command}»."
        if not self.sources:
            raise MusicError("музыка на компьютере не подключена")
        places = self.places(where)
        if places != self.player.outputs:
            self.player.set_outputs(places)
        if name not in self.sources:
            raise MusicError(f"источник «{name}» не подключён; есть: {', '.join(self.sources)}")
        source = self.sources[name]
        tracks = await source.search(query, QUEUE[name])
        if not tracks:
            raise MusicError(f"по запросу «{query}» ничего не нашлось")
        endless = getattr(source, "endless", None)
        self.player.play(tracks, source.more if endless and endless(query) else None)
        return spoken(tracks[0].label)
