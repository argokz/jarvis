"""Компьютер, где запущено ядро: громкость (PipeWire, wpctl), плееры (MPRIS по D-Bus, gdbus),
открыть сайт или видео YouTube в браузере по умолчанию.

MPRIS поддерживают браузеры и почти все плееры, поэтому «пауза» и «следующий трек» работают и для
YouTube или Яндекс Музыки во вкладке. Включается переменной JARVIS_PC_CONTROL — ядро на сервере без
экрана и звука этих инструментов не получит.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from urllib.parse import quote_plus, urlsplit

from . import files

SINK = "@DEFAULT_AUDIO_SINK@"
MPRIS = "org.mpris.MediaPlayer2."
STEP = 10
TIMEOUT = 3.0
SEARCH_TIMEOUT = 15.0  # поиск видео идёт в интернет

VOLUME_ACTIONS = ("get", "set", "up", "down", "mute", "unmute")
VOLUME_TARGETS = ("media", "system")
# Чьи звуковые потоки считаются «музыкой и видео»: браузеры и плееры. Голос ассистента сюда не входит,
# поэтому «сделай музыку тише» не трогает ни его, ни общую громкость.
MEDIA_APPS = re.compile(r"firefox|librewolf|chrom|brave|yandex|vivaldi|opera|edge|mpv|vlc|spotify|rhythmbox|"
                        r"celluloid|totem|showtime|audacious|clementine|strawberry|elisa|lollypop|amberol|kodi|"
                        r"smplayer|haruna|deadbeef|cmus|mpd", re.I)
MEDIA_ACTIONS = {"play": "Play", "pause": "Pause", "toggle": "PlayPause", "next": "Next", "previous": "Previous",
                 "stop": "Stop"}
SEEK_ACTIONS = ("seek", "restart")
STATUS = {"Playing": "играет", "Paused": "на паузе", "Stopped": "остановлен"}

# Описания для обеих моделей: быстрый роутер получает их как есть, агент — через свой MCP-сервер.
VOLUME_TOOL = {
    "name": "pc_volume",
    "description": "Громкость на компьютере. action: get — узнать, set — установить value процентов, "
                   "up / down — прибавить или убавить на value процентов (по умолчанию 10), mute / unmute — "
                   "выключить или вернуть звук. target: media (по умолчанию) — музыка и видео: музыка "
                   "ассистента, браузеры, плееры; голос ассистента при этом не меняется. system — общая "
                   "громкость компьютера, только если пользователь прямо сказал «общую», «системную», "
                   "«всего компьютера».",
    "input_schema": {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": list(VOLUME_ACTIONS)},
                       "value": {"type": "integer", "minimum": 0, "maximum": 100},
                       "target": {"type": "string", "enum": list(VOLUME_TARGETS)}},
        "required": ["action"],
    },
}
MEDIA_TOOL = {
    "name": "pc_media",
    "description": "Воспроизведение на компьютере: музыка, которую включил ассистент, браузер или плеер. "
                   "action: status — что играет, pause, play — продолжить, toggle, next — следующий трек "
                   "(«дальше», «следующая»), previous — предыдущий, stop — выключить совсем, restart — этот же "
                   "трек сначала («повтори»), seek — перемотать на seconds секунд: вперёд больше нуля, "
                   "назад («назад на 10», «отмотай») меньше нуля; «перемотай на 30 секунд» — вперёд.",
    "input_schema": {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": ["status", *MEDIA_ACTIONS, *SEEK_ACTIONS]},
                       "seconds": {"type": "integer", "minimum": -3600, "maximum": 3600}},
        "required": ["action"],
    },
}
OPEN_TOOL = {
    "name": "pc_open_url",
    "description": "Открыть сайт в браузере на компьютере. url — адрес с http:// или https://.",
    "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
}
YOUTUBE_TOOL = {
    "name": "pc_youtube",
    "description": "Найти видео на YouTube и открыть его в браузере на компьютере. query — что искать: "
                   "название, исполнитель, тема. Возвращает название открытого видео.",
    "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
}
NOTIFY_TOOL = {
    "name": "pc_notify",
    "description": "Показать уведомление на экране компьютера. text — текст, title — заголовок (необязательно).",
    "input_schema": {"type": "object", "properties": {"text": {"type": "string"}, "title": {"type": "string"}},
                     "required": ["text"]},
}
TOOLS = [VOLUME_TOOL, MEDIA_TOOL, OPEN_TOOL, YOUTUBE_TOOL, NOTIFY_TOOL]


class PCError(Exception):
    pass


async def _run(*args: str, timeout: float = TIMEOUT) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError as e:
        raise PCError(f"не найдена программа {args[0]}") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError as e:
        proc.kill()
        raise PCError(f"{args[0]} не ответил вовремя") from e
    if proc.returncode:
        raise PCError(f"{args[0]}: {err.decode(errors='replace').strip()[:200] or proc.returncode}")
    return out.decode(errors="replace")


def needs_answer(name: str, args: dict) -> bool:
    """По результату вызова модель должна ещё ответить: спросили состояние или нашли видео."""
    return name == "pc_youtube" or args.get("action") in ("get", "status")


def clean_url(url: str) -> str:
    """Только http(s): file://, javascript: и свои схемы приложений браузеру не передаём."""
    url = url.strip()
    if "://" not in url and re.fullmatch(r"[\w.-]+\.[a-zA-Zа-яА-Я]{2,}(/\S*)?", url):
        url = "https://" + url  # «habr.com» без схемы
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or re.search(r"[\s\x00-\x1f]", url):
        raise PCError("открыть можно только адрес сайта, начинающийся с http:// или https://")
    return url


def find_ytdlp() -> str | None:
    """yt-dlp из PATH или из ~/.local/bin (в PATH сервиса systemd этой папки нет)."""
    local = Path.home() / ".local" / "bin" / "yt-dlp"
    return shutil.which("yt-dlp") or (str(local) if local.exists() else None)


class PC:
    def __init__(self, run=_run, opener=files.open_path, ytdlp=find_ytdlp, player=None):
        self._run, self._open, self._ytdlp = run, opener, ytdlp
        self.player = player  # музыка ассистента (music.Player): ей команды достаются первой
        self._ducked: dict[str, float] = {}  # приглушённые на время разговора потоки: id → громкость до этого
        self._duck_factor = 1.0
        self._duck_lock = asyncio.Lock()

    async def call(self, name: str, args: dict) -> str:
        if name == "pc_volume":
            return await self.volume(str(args.get("action", "")), args.get("value"), str(args.get("target") or "media"))
        if name == "pc_media":
            return await self.media(str(args.get("action", "")), args.get("seconds"))
        if name == "pc_open_url":
            return self.open_url(str(args.get("url", "")))
        if name == "pc_youtube":
            return await self.youtube(str(args.get("query", "")))
        if name == "pc_notify":
            return await self.notify(str(args.get("text", "")), str(args.get("title") or ""))
        raise PCError(f"нет такого инструмента: {name}")

    # --- громкость ----------------------------------------------------------
    async def _volume(self) -> str:
        out = await self._run("wpctl", "get-volume", SINK)
        m = re.search(r"([\d.]+)", out)
        if not m:
            raise PCError(f"не понял ответ wpctl: {out.strip()[:80]}")
        level = f"Громкость {round(float(m[1]) * 100)}%"
        return level + ", звук выключен" if "MUTED" in out else level

    @staticmethod
    def _amount(action: str, value) -> int | None:
        if action not in VOLUME_ACTIONS:
            raise PCError(f"action должен быть одним из: {', '.join(VOLUME_ACTIONS)}")
        if action not in ("set", "up", "down"):
            return None
        if value is None and action == "set":
            raise PCError("для set нужно value — проценты от 0 до 100")
        try:
            return max(0, min(100, int(STEP if value is None else value)))
        except (TypeError, ValueError) as e:
            raise PCError("value должен быть целым числом процентов") from e

    async def volume(self, action: str, value=None, target: str = "system") -> str:
        """target=media — музыка и видео отдельно от остального; system — общая громкость."""
        if target not in VOLUME_TARGETS:
            raise PCError(f"target должен быть одним из: {', '.join(VOLUME_TARGETS)}")
        pct = self._amount(action, value)
        if target == "media":
            player = self.player if self.player is not None and getattr(self.player, "active", False) else None
            streams = await self.media_streams()
            if player or streams:
                return await self._media_volume(action, pct, player, streams)
        if action in ("set", "up", "down"):
            arg = f"{pct}%" + {"set": "", "up": "+", "down": "-"}[action]
            await self._run("wpctl", "set-volume", "-l", "1.0", SINK, arg)  # -l 1.0: не выше 100%
        elif action in ("mute", "unmute"):
            await self._run("wpctl", "set-mute", SINK, "1" if action == "mute" else "0")
        level = await self._volume()
        if target == "media":
            return "Музыка и видео сейчас не играют. Общая громкость: " + level[len("Громкость "):] \
                if action == "get" else "Музыка и видео сейчас не играют, поэтому изменил общую громкость. " + level
        return level

    # --- музыка и видео отдельно от общей громкости ----------------------------------------------
    async def media_streams(self) -> list[dict]:
        """Звуковые потоки браузеров и плееров в PipeWire: [{id, name}]. Нет pw-dump — пусто."""
        try:
            nodes = json.loads(await self._run("pw-dump"))
        except (PCError, ValueError):
            return []
        found = []
        for node in nodes if isinstance(nodes, list) else []:
            props = ((node or {}).get("info") or {}).get("props") or {}
            if node.get("type") != "PipeWire:Interface:Node" or props.get("media.class") != "Stream/Output/Audio":
                continue
            binary = str(props.get("application.process.binary") or "")
            name = str(props.get("application.name") or binary or props.get("node.name") or "")
            if binary == "ffplay" or name.startswith("Jarvis"):  # своя музыка управляется плеером
                continue
            if MEDIA_APPS.search(f"{binary} {name}"):
                found.append({"id": str(node["id"]), "name": name or binary})
        return found

    async def _stream_volume(self, node: str) -> tuple[float, bool]:
        out = await self._run("wpctl", "get-volume", node)
        m = re.search(r"([\d.]+)", out)
        if not m:
            raise PCError(f"не понял ответ wpctl: {out.strip()[:80]}")
        return float(m[1]), "MUTED" in out

    async def _media_volume(self, action: str, pct: int | None, player, streams: list[dict]) -> str:
        parts = []
        if player is not None:
            if pct is not None:
                player.set_level(pct if action == "set" else player.level + (pct if action == "up" else -pct))
            elif action in ("mute", "unmute"):
                player.set_level(muted=action == "mute")
            parts.append(f"музыка ассистента {player.describe_level()}")
        async with self._duck_lock:
            for st in streams:
                node = st["id"]
                try:
                    current, muted = await self._stream_volume(node)
                    real = self._ducked.get(node, current)  # приглушён ради ассистента — считаем от прежней
                    if pct is not None:
                        real = min(1.0, max(0.0, pct / 100 if action == "set"
                                            else real + (pct if action == "up" else -pct) / 100))
                        if node in self._ducked:
                            self._ducked[node] = real  # после разговора вернётся уже новая громкость
                        await self._run("wpctl", "set-volume", node,
                                        f"{real * (self._duck_factor if node in self._ducked else 1):.3f}")
                    elif action in ("mute", "unmute"):
                        muted = action == "mute"
                        await self._run("wpctl", "set-mute", node, "1" if muted else "0")
                    parts.append(f"{st['name']} {round(real * 100)}%" + (", без звука" if muted else ""))
                except PCError:
                    continue  # поток исчез, пока мы с ним работали
        if not parts:
            return "Музыка и видео сейчас не играют."
        return "Громкость: " + "; ".join(parts)

    async def duck(self, factor: float) -> None:
        """Пока ассистент слушает и говорит: звук браузеров и плееров — в factor раз тише."""
        if not 0 < factor < 1:
            return
        async with self._duck_lock:
            self._duck_factor = factor
            for st in await self.media_streams():
                node = st["id"]
                if node in self._ducked:
                    continue
                with contextlib.suppress(PCError):
                    level, _ = await self._stream_volume(node)
                    self._ducked[node] = level
                    await self._run("wpctl", "set-volume", node, f"{level * factor:.3f}")

    async def unduck(self) -> None:
        async with self._duck_lock:
            ducked, self._ducked = self._ducked, {}
            for node, level in ducked.items():
                with contextlib.suppress(PCError):  # поток мог закончиться за время разговора
                    await self._run("wpctl", "set-volume", node, f"{level:.3f}")

    # --- плееры -------------------------------------------------------------
    async def _gdbus(self, dest: str, path: str, method: str, *args: str) -> str:
        return await self._run("gdbus", "call", "--session", "--dest", dest, "--object-path", path,
                               "--method", method, *args)

    async def _prop(self, player: str, name: str) -> str:
        return await self._gdbus(player, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties.Get",
                                 "org.mpris.MediaPlayer2.Player", name)

    async def players(self) -> list[dict]:
        names = await self._gdbus("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.ListNames")
        out = []
        for bus in sorted(set(re.findall(r"'(" + re.escape(MPRIS) + r"[^']+)'", names))):
            try:
                status = re.search(r"'(\w+)'", await self._prop(bus, "PlaybackStatus"))
                meta = await self._prop(bus, "Metadata")
            except PCError:
                continue  # плеер закрылся между запросами
            title = re.search(r"'xesam:title': <(['\"])(.*?)\1>", meta)
            artist = re.search(r"'xesam:artist': <\[(['\"])(.*?)\1", meta)
            track = " — ".join(x[2] for x in (artist, title) if x and x[2])
            out.append({"bus": bus, "app": bus.removeprefix(MPRIS).split(".")[0],
                        "status": status[1] if status else "", "track": track})
        return out

    @staticmethod
    def _describe(p: dict) -> str:
        return f"{p['app']}: {STATUS.get(p['status'], p['status'] or 'неизвестно')}" + (f", {p['track']}" if p["track"] else "")

    async def media(self, action: str, seconds=None) -> str:
        if action != "status" and action not in MEDIA_ACTIONS and action not in SEEK_ACTIONS:
            raise PCError(f"action должен быть одним из: status, {', '.join([*MEDIA_ACTIONS, *SEEK_ACTIONS])}")
        if action == "seek":
            try:
                seconds = int(seconds)
            except (TypeError, ValueError):
                seconds = 0
            if not seconds:
                raise PCError("на сколько перемотать: нужно seconds, меньше нуля — назад")
        own = self.player if self.player is not None and self.player.active else None
        if own and action != "status":
            return own.control(action, seconds)
        try:
            players = await self.players()
        except PCError:
            if not own:
                raise
            players = []
        if not players and not own:
            raise PCError("на компьютере нет запущенных плееров: ничего не играет ни в браузере, ни в приложениях")
        if action == "status":
            return "\n".join([*([own.status()] if own else []), *map(self._describe, players)])
        playing = [p for p in players if p["status"] == "Playing"]
        if action in ("pause", "stop"):
            targets = playing            # на паузу — всё, что играет
        elif action == "play":
            targets = [] if playing else [p for p in players if p["status"] == "Paused"][:1] or players[:1]
        else:
            targets = (playing or players)[:1]
        for p in targets:
            if action in SEEK_ACTIONS:
                # Seek — сдвиг в микросекундах; сдвиг до начала MPRIS обрезает нулём. «--»: число может быть
                # отрицательным, а gdbus принял бы его за свой ключ
                shift = seconds * 1_000_000 if action == "seek" else -10 ** 12
                await self._gdbus(p["bus"], "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player.Seek",
                                  "--", str(shift))
            else:
                await self._gdbus(p["bus"], "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player." + MEDIA_ACTIONS[action])
        if not targets:
            return "Уже играет: " + self._describe(playing[0]) if action == "play" else "Сейчас ничего не играет."
        return "Выполнено: " + ", ".join(p["app"] for p in targets)

    # --- уведомление ----------------------------------------------------------
    async def notify(self, text: str, title: str = "") -> str:
        text, title = " ".join(text.split())[:500], " ".join(title.split())[:80]
        if not text:
            raise PCError("пустое уведомление: нужен text")
        # «--» отделяет текст от ключей программы: он может начинаться с дефиса
        await self._run("notify-send", "--app-name=Jarvis", "--", title or "Jarvis", text)
        return "Показал уведомление на экране."

    # --- браузер ------------------------------------------------------------
    def open_url(self, url: str) -> str:
        url = clean_url(url)
        self._open(url)
        return f"Открыл {url}"

    async def youtube(self, query: str) -> str:
        query = " ".join(query.split())
        if not query:
            raise PCError("пустой запрос: что искать на YouTube?")
        found = None
        binary = self._ytdlp()
        if binary:
            try:
                out = await self._run(binary, "--flat-playlist", "--no-warnings", "--print",
                                      "%(id)s\t%(title)s\t%(channel)s", "ytsearch1:" + query, timeout=SEARCH_TIMEOUT)
                found = re.match(r"([\w-]{11})\t([^\t\n]*)\t?([^\t\n]*)", out)
            except PCError:
                found = None  # поиск не сработал — ниже откроем страницу результатов
        if not found:
            self._open("https://www.youtube.com/results?search_query=" + quote_plus(query))
            return f"Точное видео найти не удалось, открыл страницу поиска YouTube по запросу «{query}»."
        self._open("https://www.youtube.com/watch?v=" + found[1])
        channel = found[3] if found[3] not in ("", "NA") else ""
        return f"Открыл на YouTube: {found[2]}" + (f" (канал {channel})" if channel else "")

    # --- телеметрия, аудиовыходы и питание ----------------------------------
    _cpu_prev: tuple[int, int] | None = None

    @classmethod
    def _read_cpu_stat(cls) -> tuple[int, int] | None:
        with contextlib.suppress(OSError, ValueError, IndexError):
            parts = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[1:]
            nums = [int(x) for x in parts]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            return sum(nums), idle
        return None

    async def _cpu_percent(self) -> float:
        cur = self._read_cpu_stat()
        if cur is None:
            return 0.0
        prev = PC._cpu_prev
        if prev is None or cur[0] <= prev[0]:
            PC._cpu_prev = cur
            await asyncio.sleep(0.06)
            nxt = self._read_cpu_stat()
            if nxt is None or nxt[0] <= cur[0]:
                return 0.0
            prev, cur = cur, nxt
        PC._cpu_prev = cur
        total_d = cur[0] - prev[0]
        idle_d = cur[1] - prev[1]
        return round(max(0.0, min(100.0, (1.0 - idle_d / total_d) * 100.0)), 1) if total_d > 0 else 0.0

    @staticmethod
    def _mem_info() -> tuple[float, float, float]:
        info: dict[str, int] = {}
        with contextlib.suppress(OSError):
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if ":" in line:
                    k, rest = line.split(":", 1)
                    nums = rest.strip().split()
                    if nums and nums[0].isdigit():
                        info[k] = int(nums[0])
        total_kb = info.get("MemTotal", 0)
        avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
        if total_kb <= 0:
            return 0.0, 0.0, 0.0
        used_kb = max(0, total_kb - avail_kb)
        return (
            round(used_kb / total_kb * 100.0, 1),
            round(used_kb / (1024 * 1024), 1),
            round(total_kb / (1024 * 1024), 1),
        )

    @staticmethod
    def _cpu_temp() -> float | None:
        candidates: list[float] = []
        for pattern in ("/sys/class/hwmon/hwmon*/temp*_input", "/sys/class/thermal/thermal_zone*/temp"):
            for p in Path("/").glob(pattern.lstrip("/")):
                with contextlib.suppress(OSError, ValueError):
                    val = int(p.read_text(encoding="utf-8").strip()) / 1000.0
                    if 10.0 <= val <= 115.0:
                        candidates.append(val)
        return round(max(candidates), 1) if candidates else None

    @staticmethod
    def _camera_busy() -> bool:
        """Проверяет, держит ли какой-либо процесс текущего пользователя открытым /dev/video*."""
        uid = os.getuid() if hasattr(os, "getuid") else -1
        for proc_dir in Path("/proc").iterdir() if Path("/proc").is_dir() else ():
            if not proc_dir.name.isdigit():
                continue
            with contextlib.suppress(OSError):
                if uid >= 0 and proc_dir.stat().st_uid != uid:
                    continue
                fd_dir = proc_dir / "fd"
                for fd in fd_dir.iterdir():
                    with contextlib.suppress(OSError):
                        target = os.readlink(fd)
                        if target.startswith("/dev/video"):
                            return True
        return False

    async def audio_sinks(self) -> tuple[list[dict], list[str]]:
        """Возвращает (список аудиовыходов [{id, name, default}], список программ с открытым микрофоном)."""
        try:
            nodes = json.loads(await self._run("pw-dump"))
        except (PCError, ValueError):
            return [], []
        if not isinstance(nodes, list):
            return [], []
        default_sink_name = ""
        for item in nodes:
            if item.get("type") == "PipeWire:Interface:Metadata":
                for m in item.get("metadata") or ():
                    if isinstance(m, dict) and m.get("key") == "default.audio.sink":
                        val = m.get("value")
                        default_sink_name = str(val.get("name") if isinstance(val, dict) else val or "")
        sinks: list[dict] = []
        mic_apps: list[str] = []
        for item in nodes:
            if item.get("type") != "PipeWire:Interface:Node":
                continue
            info = item.get("info") or {}
            props = info.get("props") or {}
            mclass = props.get("media.class")
            if mclass == "Audio/Sink":
                node_name = str(props.get("node.name") or "")
                desc = str(props.get("node.description") or props.get("node.nick") or node_name or item.get("id"))
                sinks.append({
                    "id": str(item["id"]),
                    "name": desc,
                    "default": bool(default_sink_name and node_name == default_sink_name),
                })
            elif mclass == "Stream/Input/Audio" and info.get("state") == "running":
                app_name = str(props.get("application.name") or props.get("node.name") or "")
                binary = str(props.get("application.process.binary") or "")
                if "jarvis" not in f"{app_name} {binary}".lower():
                    mic_apps.append(app_name or binary or "микрофон")
        return sinks, mic_apps

    async def set_audio_sink(self, sink_id: str) -> str:
        clean_id = sink_id.strip()
        if not clean_id.isdigit():
            sinks, _ = await self.audio_sinks()
            matched = next((s for s in sinks if clean_id.lower() in s["name"].lower()), None)
            if not matched:
                raise PCError(f"аудиовыход «{sink_id}» не найден")
            clean_id = matched["id"]
        await self._run("wpctl", "set-default", clean_id)
        return f"Аудиовыход переключён (id {clean_id})."

    async def power(self, action: str) -> str:
        act = action.strip().lower()
        if act == "lock":
            await self._run("loginctl", "lock-session")
            return "Экран компьютера заблокирован."
        if act == "suspend":
            await self._run("systemctl", "suspend")
            return "Компьютер переведён в режим сна."
        raise PCError("power: допустимы lock (заблокировать) или suspend (сон)")

    async def telemetry(self) -> dict:
        cpu_pct, (sinks, mic_apps) = await asyncio.gather(self._cpu_percent(), self.audio_sinks())
        ram_pct, ram_used_gb, ram_total_gb = self._mem_info()
        disk_free_gb = 0.0
        with contextlib.suppress(OSError):
            disk_free_gb = round(shutil.disk_usage("/").free / (1024 ** 3), 1)
        cam_busy = await asyncio.to_thread(self._camera_busy)
        return {
            "enabled": True,
            "ts": round(time.time(), 1),
            "cpu_pct": cpu_pct,
            "ram_pct": ram_pct,
            "ram_used_gb": ram_used_gb,
            "ram_total_gb": ram_total_gb,
            "disk_free_gb": disk_free_gb,
            "temp_c": self._cpu_temp(),
            "mic_busy": bool(mic_apps),
            "mic_apps": mic_apps,
            "camera_busy": cam_busy,
            "sinks": sinks,
        }
