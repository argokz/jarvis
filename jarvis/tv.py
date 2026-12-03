"""Телевизор на Android TV (Xiaomi TV и др.) через интеграцию Android TV Remote в Home Assistant.

В отличие от Google Cast (`media_player`), сущность `remote.*` реально усыпляет и будит экран телевизора
без заставки Home Assistant, нажимает кнопки пульта (стрелки, OK, Назад, Домой, громкость), открывает
приложения (YouTube, Кинопоиск, Rutube, VK Видео, Иви, Okko, Wink) и включает найденное видео YouTube.
"""
from __future__ import annotations

import asyncio
import contextlib
import difflib
import logging
import re
import shlex
import time
from urllib.parse import quote_plus, urlsplit

import httpx

from . import pc, tv_apps

log = logging.getLogger("jarvis.tv")

TIMEOUT = 8.0
SEARCH_TIMEOUT = 15.0

KEYS: dict[str, str] = {
    "up": "DPAD_UP",
    "down": "DPAD_DOWN",
    "left": "DPAD_LEFT",
    "right": "DPAD_RIGHT",
    "ok": "DPAD_CENTER",
    "back": "BACK",
    "home": "HOME",
    "menu": "MENU",
    "vol_up": "VOLUME_UP",
    "vol_down": "VOLUME_DOWN",
    "mute": "MUTE",
    "play_pause": "MEDIA_PLAY_PAUSE",
    "play": "MEDIA_PLAY",
    "pause": "MEDIA_PAUSE",
    "stop": "MEDIA_STOP",
    "next": "MEDIA_NEXT",
    "previous": "MEDIA_PREVIOUS",
    "forward": "MEDIA_FAST_FORWARD",
    "rewind": "MEDIA_REWIND",
    "ch_up": "CHANNEL_UP",
    "ch_down": "CHANNEL_DOWN",
    "input": "TV_INPUT",
}
REMOTE_COMMANDS = frozenset(KEYS.values()) | {"PLAY_PAUSE"}

# Приложения Android TV: человеческое имя / синонимы → activity (deep link или пакет Android)
APPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("YouTube", "https://www.youtube.com", ("youtube", "ютуб", "ютьюб", "ютубе")),
    ("Кинопоиск", "https://hd.kinopoisk.ru", ("кинопоиск", "kinopoisk", "hd.kinopoisk")),
    ("VK Видео", "https://vkvideo.ru", ("vk", "вк", "вк видео", "vk video", "vkvideo")),
    ("Rutube", "https://rutube.ru", ("rutube", "рутуб", "рутьюб")),
    ("Иви", "https://www.ivi.ru", ("иви", "ivi")),
    ("Okko", "https://okko.tv", ("окко", "okko")),
    ("Wink", "https://wink.ru", ("винк", "wink")),
    ("Perfect Player", "com.niklabs.pp", ("perfect player", "perfectplayer", "перфект плеер", "перфект", "каналы",
                                          "тв каналы", "телеканалы", "телевидение")),
    ("Qino", "kz.tele2.tv", ("qino", "квино", "кино тв")),
    ("Lampa", "top.rootu.lampa", ("lampa", "лампа")),
    ("ТВ-вход", "com.xiaomi.mitv.tvplayer", ("тв", "антенна", "эфир")),
)

# Пакеты приложений для запуска через ADB. Android TV Remote на части телевизоров (Xiaomi) пакет не открывает,
# а ссылку https отдаёт браузеру, если приложение её себе не забрало, — так Кинопоиск и Иви уходили в браузер.
PACKAGES: dict[str, str] = {
    "YouTube": "com.google.android.youtube.tv",
    "Кинопоиск": "ru.kinopoisk.tv",
    "VK Видео": "com.vk.vkvideo",
    "Rutube": "ru.rutube.app",
    "Иви": "ru.ivi.client",
    "Okko": "ru.more.play",
    "Wink": "ru.rt.video.app.tv",
    "Perfect Player": "com.niklabs.pp",
    "Qino": "kz.tele2.tv",
    "Lampa": "top.rootu.lampa",
    "ТВ-вход": "com.xiaomi.mitv.tvplayer",
}
CHANNELS_APP = "com.niklabs.pp"   # каналы по номеру — в Perfect Player
CHANNEL_WAIT = 4.0                # столько ждём, пока Perfect Player откроется, прежде чем набирать номер
ADB_TIMEOUT = 8.0
UI_TIMEOUT = 25.0
# старый файл — прочь: если экран не успокоился и снимок не сделан, лучше пусто, чем прошлый экран
UI_DUMP = ("rm -f /sdcard/jarvis_ui.xml; uiautomator dump /sdcard/jarvis_ui.xml >/dev/null 2>&1; "
           "cat /sdcard/jarvis_ui.xml 2>/dev/null")                 # снимок экрана ждёт, пока анимация успокоится: у Кинопоиска это долго
# Экран выбора профиля («Кто смотрит Иви?»): выделен текущий аккаунт — после запуска нажимаем OK
PROFILE_APPS = frozenset({"ru.ivi.client", "ru.kinopoisk.tv", "ru.more.play", "ru.rt.video.app.tv", "com.vk.vkvideo"})
PROFILE_RE = re.compile(r"кто\s+(?:смотрит|будет\s+смотреть)|выберите\s+профиль|who.?s\s+watching", re.I)
PROFILE_WAIT = 12.0               # столько после запуска ждём экрана профилей
PROFILE_STEP = 1.0
PLAYLIST_TTL = 6 * 3600
IVI_SEARCH = "https://api.ivi.ru/mobileapi/search/v7/"   # открытый поиск Иви: тот же, что на сайте
KINOPOISK = "ru.kinopoisk.tv"
KP_WAIT = 60.0
KP_OPEN = 2.5                     # экран поиска открывается                    # холодный запуск Кинопоиска и появление результатов
NAV = {"back": "KEYCODE_BACK", "left": "KEYCODE_DPAD_LEFT", "right": "KEYCODE_DPAD_RIGHT", "up": "KEYCODE_DPAD_UP",
       "down": "KEYCODE_DPAD_DOWN", "ok": "KEYCODE_DPAD_CENTER"}           # плейлист каналов перечитываем не чаще
NUMBER_WORDS = {"один": "1", "одна": "1", "два": "2", "две": "2", "три": "3", "четыре": "4", "пять": "5",
                "шесть": "6", "семь": "7", "восемь": "8", "девять": "9", "десять": "10", "двадцать четыре": "24"}
NOISE = frozenset({"hd", "fhd", "uhd", "sd", "4k", "hdr", "канал", "тв", "tv", "orig", "original"})

ACTIVITY_NAMES: dict[str, str] = {
    "com.google.android.youtube.tv": "YouTube",
    "com.google.android.youtube.tvkids": "YouTube Kids",
    "ru.kinopoisk.tv": "Кинопоиск",
    "com.vk.vkvideo": "VK Видео",
    "ru.rutube.app": "Rutube",
    "ru.ivi.client": "Иви",
    "ru.more.play": "Okko",
    "ru.rt.video.app.tv": "Wink",
    "com.xiaomi.mitv.tvplayer": "ТВ",
    "com.mxtech.videoplayer.pro": "MX Player",
    "com.mxtech.videoplayer.ad": "MX Player",
    "org.videolan.vlc": "VLC",
    "com.plexapp.android": "Plex",
    "com.google.android.tvlauncher": "Главный экран",
    "com.mitv.tvhome": "Главный экран",
    "com.niklabs.pp": "Perfect Player",
    "kz.tele2.tv": "Qino",
    "top.rootu.lampa": "Lampa",
    "com.yandex.browser.tv": "Яндекс Браузер",
    "org.smarttube.stable": "YouTube (SmartTube)",
    "org.smarttube.beta": "YouTube (SmartTube)",
    "com.vk.tv": "VK Видео",
}

# YouTube без рекламы: если на телевизоре стоит SmartTube, видео, каналы и поиск открываем в нём
YOUTUBE_ALT = ("org.smarttube.stable", "org.smarttube.beta", "com.liskovsoft.smarttubetv", "com.liskovsoft.smarttubetv.beta")
PLAY_BUTTONS = (r"^\s*(Продолжить|Досмотреть)", r"^\s*Смотреть(?!\s+(сначала|с\s+начала))", r"^\s*(Начать|Воспроизвести)")
CONTINUE_AGAIN = (r"^\s*Продолжить\s*$",)
SKIP_PROMO = (r"^\s*Пропустить(\s+рекламу)?\s*$",)
# у Lampa и Qino поиск без категории DEFAULT — только явным адресом окна
SEARCH_ACTIVITY = {"top.rootu.lampa": "top.rootu.lampa/.MainActivity",
                   "kz.tele2.tv": "kz.tele2.tv/com.tangiblegames.mediaapp.MainActivity"}
SEARCH_APPS = {"lampa": "top.rootu.lampa", "лампа": "top.rootu.lampa", "qino": "kz.tele2.tv", "квино": "kz.tele2.tv"}
QINO_COLD = 14.0                  # холодный запуск Qino: ссылку он принимает, только когда уже открыт
QINO_CARD = 5.0                   # карточка по ссылке
LAMPA_LOAD = 18.0                 # Lampa запускается и загружает плагины
LAMPA_LIST = 9.0                  # экран онлайн-источников показывает список озвучек или серий
PLAY_CHECK = 30.0                 # столько ждём, что фильм пошёл (звук из приложения или плеера)
KP_MIN_SCORE = 0.8                # ниже — в Кинопоиске нужного нет: похожее не открываем
VOLUME_RE = re.compile(r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]")

PACKAGE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z0-9_]+){1,8}$")

TOOL = {
    "name": "tv_control",
    "description": (
        "Управление телевизором (Android TV): настоящее включение и выключение без заставки, пульт, громкость, "
        "запуск приложений и видео YouTube на экране ТВ. "
        "action: power_on — включить ТВ; power_off — выключить ТВ в спящий режим; status — включён ли и что открыто; "
        "stop_video — остановить или выключить фильм, видео, сериал на ТВ (пауза и выход на главный экран, с проверкой; "
        "leave: false — только пауза); "
        "key — нажать кнопку пульта (key: up, down, left, right, ok, back, home, menu, vol_up, vol_down, mute, "
        "play_pause, play, pause, stop, next, previous, forward — перемотать вперёд, rewind — назад, ch_up, ch_down, input; "
        "repeats — сколько раз, например 5 для громкости); "
        "app — открыть приложение или ссылку на ТВ (app: YouTube, Кинопоиск, Иви, Qino, Perfect Player, Lampa, VK Видео, "
        "Rutube, Okko, Wink или https://…); channel — включить телеканал в Perfect Player по номеру (number) или названию (name: «Первый канал», «Матч ТВ»); "
        "«следующий / предыдущий канал» — key ch_up / ch_down; "
        "youtube — найти видео на YouTube по query и сразу включить его на телевизоре (channel: true — открыть канал, "
        "«включи канал Wylsacom»); volume — громкость ТВ точно в процентах (value 0–100) или узнать её (без value); "
        "search — найти фильм или сериал по точному названию (query, можно с годом: «Брат 1997») и сразу включить: "
        "без app — по очереди Иви, Кинопоиск, Qino, Lampa; app «Иви», «Кинопоиск», «Lampa» или «Qino» — только там; "
        "play: false — только открыть карточку (если сказали «найди, но не включай»)."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["power_on", "power_off", "status", "key", "app", "channel", "youtube", "search",
                                                    "volume", "stop_video"]},
            "leave": {"type": "boolean"},
            "value": {"type": "integer", "minimum": 0, "maximum": 100},
            "channel": {"type": "boolean"},
            "play": {"type": "boolean"},
            "number": {"type": "integer", "minimum": 1, "maximum": 9999},
            "name": {"type": "string"},
            "key": {"type": "string", "enum": list(KEYS)},
            "repeats": {"type": "integer", "minimum": 1, "maximum": 15},
            "app": {"type": "string"},
            "query": {"type": "string"},
        },
        "required": ["action"],
    },
}


class TVError(Exception):
    pass


def app_title(activity: str) -> str:
    """Читаемое название запущенного приложения Android TV по пакету или адресу."""
    raw = (activity or "").strip()
    if not raw:
        return ""
    if raw in ACTIVITY_NAMES:
        return ACTIVITY_NAMES[raw]
    low = raw.lower()
    for title, target, aliases in APPS:
        if low == target.lower() or any(a in low for a in aliases):
            return title
    return raw.rsplit(".", 1)[-1] if "." in raw and "://" not in raw else raw[:40]


def resolve_app(raw: str) -> tuple[str, str] | None:
    """(Название, activity) для известного приложения, https-ссылки или имени Android-пакета."""
    val = " ".join((raw or "").split())
    if not val or any(ord(c) < 32 for c in val):
        return None
    low = val.lower()
    for title, target, aliases in APPS:
        if low == title.lower() or low in aliases:
            return title, target
    if low.startswith(("http://", "https://")):
        parts = urlsplit(val)
        if parts.hostname and not re.search(r"\s", val):
            return parts.hostname, val
        return None
    if PACKAGE_RE.fullmatch(val):
        return app_title(val), val
    return None


async def search_youtube_url(query: str, ytdlp=pc.find_ytdlp, runner=pc._run) -> tuple[str, str]:
    """Найти видео YouTube: возвращает (url, подпись)."""
    q = " ".join((query or "").split())
    if not q:
        raise TVError("укажите, что найти на YouTube")
    binary = ytdlp()
    if binary:
        try:
            out = await runner(
                binary, "--flat-playlist", "--no-warnings", "--print",
                "%(id)s\t%(title)s\t%(channel)s", "ytsearch1:" + q, timeout=SEARCH_TIMEOUT,
            )
            m = re.match(r"([\w-]{11})\t([^\t\n]*)\t?([^\t\n]*)", out)
            if m:
                channel = m[3] if m[3] not in ("", "NA") else ""
                label = m[2] + (f" ({channel})" if channel else "")
                return f"https://www.youtube.com/watch?v={m[1]}", label
        except pc.PCError:
            pass
    return f"https://www.youtube.com/results?search_query={quote_plus(q)}", f"поиск «{q}»"


async def search_youtube_channel(query: str, ytdlp=pc.find_ytdlp, runner=pc._run) -> tuple[str, str]:
    """Канал YouTube по названию: (url канала, название). Ищем видео и берём канал, чьё имя ближе к запросу."""
    q = " ".join((query or "").split())
    q = re.sub(r"(?i)^(?:ютуб|youtube)[-\s]*|\bканал[а-я]*\b", " ", q).strip() or q
    binary = ytdlp()
    if not q or not binary:
        raise TVError("укажите, какой канал открыть" if not q else "для поиска канала нужен yt-dlp")
    try:
        out = await runner(binary, "--flat-playlist", "--no-warnings", "--print", "%(channel_id)s\t%(channel)s",
                           "ytsearch8:" + q, timeout=SEARCH_TIMEOUT)
    except pc.PCError as e:
        raise TVError(f"YouTube не ответил: {e}") from e
    seen: dict[str, str] = {}
    for cid, name in re.findall(r"^(UC[\w-]{22})\t([^\t\n]+)$", out, re.M):
        seen.setdefault(cid, name)
    if not seen:
        raise TVError(f"канал «{q}» на YouTube не нашёлся")
    want = q.lower()
    cid = max(seen, key=lambda c: difflib.SequenceMatcher(None, want, seen[c].lower()).ratio())
    return f"https://www.youtube.com/channel/{cid}", seen[cid]


async def run_adb(*args: str, timeout: float = ADB_TIMEOUT) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec("adb", *args, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except FileNotFoundError as e:
        raise TVError("на компьютере не установлен adb (sudo apt install adb)") from e
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError as e:
        proc.kill()
        raise TVError("телевизор не ответил по ADB") from e
    return proc.returncode or 0, out.decode(errors="replace")


class Adb:
    """Телевизор по ADB (отладка по сети): запуск приложений по пакету и кнопки, которых нет у Android TV Remote."""

    def __init__(self, host: str, runner=run_adb):
        host = host.strip()
        self.host = host if ":" in host else f"{host}:5555"
        self._run, self._connected = runner, False
        self._installed: dict[str, bool] = {}

    async def shell(self, *cmd: str, check: bool = True, timeout: float | None = None) -> str:
        for attempt in (1, 2):
            if not self._connected:
                _, out = await self._run("connect", self.host)
                low = out.lower()
                if "connected to" not in low:
                    raise TVError(f"нет связи с телевизором по ADB ({self.host}): {out.strip()[:120]}. "
                                  "Включите на телевизоре отладку по сети")
                self._connected = True
            try:
                code, out = await self._run("-s", self.host, "shell", *cmd, **({"timeout": timeout} if timeout else {}))
            except TVError as e:
                if attempt == 1 and "не ответил" in str(e):
                    # соединение ADB «зависло» (ТВ засыпал, сеть моргнула): разорвать и подключиться заново
                    self._connected = False
                    with contextlib.suppress(TVError):
                        await self._run("disconnect", self.host)
                    continue
                raise
            low = out.lower()
            if "unauthorized" in low:
                self._connected = False
                raise TVError("телевизор не разрешил отладку с этого компьютера: подтвердите запрос на его экране")
            if code != 0 and attempt == 1 and any(w in low for w in ("offline", "not found", "closed", "no devices")):
                self._connected = False   # связь отвалилась (телевизор спал) — подключаемся заново один раз
                continue
            if code != 0 and check:
                raise TVError(f"ADB: {out.strip()[:150]}")
            return out
        raise TVError("нет связи с телевизором по ADB")

    async def launch(self, package: str) -> None:
        if not PACKAGE_RE.fullmatch(package):
            raise TVError(f"не похоже на пакет Android: {package}")
        for category in ("android.intent.category.LEANBACK_LAUNCHER", "android.intent.category.LAUNCHER"):
            out = await self.shell("monkey", "-p", package, "-c", category, "1", check=False)
            if "no activities found" not in out.lower():
                return
        raise TVError(f"на телевизоре нет приложения {app_title(package)}")

    async def installed(self, package: str) -> bool:
        if package not in self._installed:
            out = await self.shell("pm", "path", package, check=False)
            self._installed[package] = "package:" in out
        return self._installed[package]

    async def youtube_app(self) -> str:
        """Пакет, которым открывать YouTube: SmartTube без рекламы, если он стоит, иначе встроенный."""
        for pkg in YOUTUBE_ALT:
            if await self.installed(pkg):
                return pkg
        return PACKAGES["YouTube"]

    async def open_url(self, url: str, package: str) -> None:
        await self.shell("am", "start", "-a", "android.intent.action.VIEW", "-d", url, "-p", package)

    async def volume(self, percent: int | None = None) -> tuple[int, int]:
        """Громкость музыки/фильмов (поток 3): установить в процентах и вернуть (значение, максимум)."""
        out = await self.shell("cmd", "media_session", "volume", "--stream", "3", "--get", check=False)
        m = VOLUME_RE.search(out)
        if not m:
            raise TVError("телевизор не сообщил громкость")
        top = int(m[3]) or 100
        if percent is None:
            return int(m[1]), top
        level = round(max(0, min(100, percent)) * top / 100)
        await self.shell("cmd", "media_session", "volume", "--stream", "3", "--set", str(level), check=False)
        return level, top

    async def top_package(self) -> str:
        out = await self.shell("dumpsys", "activity", "activities", check=False)
        m = re.search(r"topResumedActivity=ActivityRecord\{\S+ \S+ ([\w.]+)/", out)
        return m[1] if m else ""

    async def sounding(self, *packages: str) -> bool:
        """Играет ли звук из этих приложений прямо сейчас (не у всех плееров есть медиасессия)."""
        pids = set()
        for pkg in packages:
            out = await self.shell("pidof", pkg, check=False)
            pids |= set(out.split())
        if not pids:
            return False
        out = await self.shell("dumpsys", "audio", check=False)
        return any(m[1] in pids for m in re.finditer(r"u/pid:\d+/(\d+) state:started", out))

    async def pixel(self, x: int, y: int) -> tuple[int, int, int]:
        """Цвет точки экрана (снимок без сжатия на самом телевизоре: 16 байт заголовка, дальше RGBA)."""
        out = await self.shell(f"screencap /sdcard/jarvis_px.raw; w=$(od -An -tu4 -N4 /sdcard/jarvis_px.raw); "
                               f"dd if=/sdcard/jarvis_px.raw bs=4 skip=$((4 + {int(y)} * w + {int(x)})) count=1 2>/dev/null "
                               f"| od -An -tu1", check=False)
        nums = [int(n) for n in out.split()[:3]]
        return (nums + [0, 0, 0])[:3]  # type: ignore[return-value]

    async def keys(self, *codes: str) -> None:
        await self.shell("input", "keyevent", *codes)

    async def ui(self) -> list[dict]:
        """Элементы экрана: {label, id, focused, focusable, box: (x1, y1, x2, y2)} — по снимку uiautomator."""
        out = await self.shell(UI_DUMP,
                               check=False, timeout=UI_TIMEOUT)
        return parse_ui(out)

    async def screen_text(self) -> str:
        """Надписи на экране (uiautomator). Приложения, которые рисуют всё сами, надписей не отдают."""
        out = await self.shell(UI_DUMP,
                               check=False)
        return " ".join(re.findall(r'(?:text|content-desc)="([^"]*)"', out))


def parse_ui(xml: str) -> list[dict]:
    nodes = []
    for raw in re.findall(r"<node [^>]*>", xml):
        a = dict(re.findall(r'([\w-]+)="([^"]*)"', raw))
        box = tuple(map(int, re.findall(r"\d+", a.get("bounds", "")))) or (0, 0, 0, 0)
        nodes.append({"label": a.get("text") or a.get("content-desc") or "", "id": a.get("resource-id", "").split("/")[-1],
                      "focused": a.get("focused") == "true", "focusable": a.get("focusable") == "true",
                      "box": box if len(box) == 4 else (0, 0, 0, 0)})
    return nodes


def focused(nodes: list[dict]) -> dict | None:
    return next((n for n in nodes if n["focused"]), None)


def center(box: tuple[int, int, int, int]) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def inside(point: tuple[float, float], box: tuple[int, int, int, int]) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def find_button(nodes: list[dict], patterns: tuple[str, ...]) -> dict | None:
    """Кнопка с надписью по первому подходящему шаблону (по порядку важности). Надпись короткая — заголовок
    диалога «Продолжить или смотреть сначала?» кнопкой не считается."""
    for pat in patterns:
        rx = re.compile(pat, re.I)
        hits = [n for n in nodes if n["label"] and len(n["label"]) <= 40 and rx.search(n["label"])
                and not re.search(r"\?|\bили\b", n["label"])]
        if hits:
            return hits[0]
    return None


def step_toward(here: tuple[int, int, int, int], target: tuple[int, int, int, int]) -> str:
    """Стрелка пульта, ведущая фокус от here к target: по оси с большим расхождением."""
    (hx, hy), (tx, ty) = center(here), center(target)
    if abs(tx - hx) >= abs(ty - hy):
        return NAV["right"] if tx > hx else NAV["left"]
    return NAV["down"] if ty > hy else NAV["up"]


# --- поиск в Кинопоиске: своей строки ввода у него нет, только экранная клавиатура ---------------

def kp_typed(query: str) -> str:
    """Что набирать на клавиатуре Кинопоиска: русские буквы и пробелы (цифры и латиницу — нет, см. kp_best)."""
    low = query.lower().replace("ё", "е").replace("ъ", "ь")
    return " ".join(re.sub(r"[^а-я ]", " ", low).split())


def kp_keyboard(nodes: list[dict]) -> dict[str, tuple[int, int]]:
    """Буква → (ряд, колонка) на экранной клавиатуре: ряды — по высоте клавиш, колонки — слева направо."""
    keys = [n for n in nodes if n["focusable"] and (re.fullmatch(r"[А-ЯЁ]", n["label"]) or n["label"] == "Пробел")]
    # клавиша в фокусе увеличена и сдвинута на пару пикселей — ряды собираем по центру с допуском
    rows: list[list[dict]] = []
    for n in sorted(keys, key=lambda k: (k["box"][1] + k["box"][3]) / 2):
        cy = (n["box"][1] + n["box"][3]) / 2
        if rows and abs(cy - (rows[-1][0]["box"][1] + rows[-1][0]["box"][3]) / 2) <= 25:
            rows[-1].append(n)
        else:
            rows.append([n])
    grid = {}
    for r, row in enumerate(rows):
        for c, n in enumerate(sorted(row, key=lambda k: (k["box"][0] + k["box"][2]) / 2)):
            grid[" " if n["label"] == "Пробел" else n["label"].lower()] = (r, c)
    return grid


def kp_moves(grid: dict[str, tuple[int, int]], start: tuple[int, int], text: str) -> list[list[str]]:
    """Нажатия стрелок и OK для каждой буквы: ряды у клавиатуры Кинопоиска одной длины, путь считается."""
    out, (r, c) = [], start
    for ch in text:
        tr, tc = grid[ch]
        step = ([NAV["down"]] * (tr - r) + [NAV["up"]] * (r - tr) + [NAV["right"]] * (tc - c)
                + [NAV["left"]] * (c - tc) + [NAV["ok"]])
        out.append(step)
        r, c = tr, tc
    return out


def kp_cards(nodes: list[dict]) -> list[dict]:
    """Карточки результатов поиска: под клавиатурой, с названием, слева направо."""
    bottom = max((n["box"][3] for n in nodes if n["label"] in ("Рус", "Eng", "123+")), default=0)
    cards = [n for n in nodes if n["focusable"] and n["label"] and n["box"][1] >= bottom
             and not n["id"].endswith("Button") and n["label"] not in ("Рус", "Eng", "123+", "Пробел", "Удалить")
             and not re.fullmatch(r"[А-ЯЁA-Z0-9]", n["label"])]
    return sorted(cards, key=lambda n: (n["box"][1], n["box"][0]))


def kp_best(query: str, titles: list[str]) -> int:
    """Номер карточки, чьё название ближе всего к запросу (цифры запроса учитываются: «брат 2»)."""
    want = " ".join(channel_words(query))

    def score(title: str) -> float:
        have = " ".join(channel_words(title))
        if have == want:
            return 3.0
        if want and all(w in have.split() for w in want.split()):
            return 2.0 + len(want) / max(len(have), 1)
        return difflib.SequenceMatcher(None, want, have).ratio()

    best = max(range(len(titles)), key=lambda i: (score(titles[i]), -i))
    return best if score(titles[best]) >= KP_MIN_SCORE else -1


# --- каналы из плейлиста Perfect Player -----------------------------------------------------------

def channel_words(name: str) -> list[str]:
    low = " " + name.lower().replace("ё", "е") + " "
    for word, digit in NUMBER_WORDS.items():
        low = re.sub(rf"(?<=\W){word}(?=\W)", digit, low)
    low = re.sub(r"\bплюс\s*(\d+)", r"+\1", low)   # «Первый канал плюс 2» — так говорят «+2»
    words = re.findall(r"[a-zа-я0-9]+|\+\d+", low)
    return [w for w in words if w not in NOISE]


def parse_m3u(text: str) -> list[tuple[int, str]]:
    """(номер, название) по порядку плейлиста; tvg-chno, если задан, — номер из плейлиста."""
    out, pending, position = [], None, 0
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            name = line.rsplit(",", 1)[-1].strip() if "," in line else ""
            m = re.search(r'tvg-chno="(\d+)"', line)
            pending = (int(m[1]) if m else 0, name)
        elif line and not line.startswith("#") and pending is not None:
            position += 1
            number, name = pending
            if name:
                out.append((number or position, name))
            pending = None
    return out


def best_channel(channels: list[tuple[int, str]], query: str) -> tuple[int, str] | None:
    want = channel_words(query)
    if not want:
        return None
    joined = " ".join(want)
    scored = []
    for number, name in channels:
        have = channel_words(name)
        if not have:
            continue
        shift = any(w.startswith("+") for w in have)   # «+2» — тот же канал со сдвигом: при равенстве — без него
        if have == want:
            score = 3.0
        elif all(w in have for w in want):
            score = 2.0 + len(want) / len(have)
        else:
            score = difflib.SequenceMatcher(None, joined, " ".join(have)).ratio()
            if score < 0.75:
                continue
        scored.append((score, not shift, -len(have), -number, number, name))
    if not scored:
        return None
    best = max(scored)
    return best[4], best[5]


class Playlist:
    """Плейлист M3U, который открыт в Perfect Player: по нему название канала превращается в номер."""

    def __init__(self, url: str, client: httpx.AsyncClient | None = None, clock=time.monotonic):
        self.url, self._client, self._clock = url.strip(), client, clock
        self._channels: list[tuple[int, str]] = []
        self._loaded = -PLAYLIST_TTL - 1.0

    async def channels(self) -> list[tuple[int, str]]:
        if self._channels and self._clock() - self._loaded < PLAYLIST_TTL:
            return self._channels
        client = self._client or httpx.AsyncClient(timeout=20, follow_redirects=True)
        try:
            r = await client.get(self.url)
            r.raise_for_status()
        except httpx.HTTPError as e:
            if self._channels:   # старый список лучше, чем никакого
                return self._channels
            raise TVError(f"не удалось скачать плейлист каналов: {type(e).__name__}") from e
        found = parse_m3u(r.text)
        if not found:
            raise TVError("в плейлисте каналов не нашлось ни одного канала (нужен M3U)")
        self._channels, self._loaded = found, self._clock()
        return found

    async def find(self, name: str) -> tuple[int, str]:
        channels = await self.channels()
        hit = best_channel(channels, name)
        if hit is None:
            near = difflib.get_close_matches(" ".join(channel_words(name)),
                                             [" ".join(channel_words(n)) for _, n in channels], n=3, cutoff=0.5)
            names = [n for _, n in channels if " ".join(channel_words(n)) in near][:3]
            raise TVError(f"канала «{name}» нет в плейлисте" + (f"; похожие: {', '.join(names)}" if names else ""))
        return hit


class TV:
    def __init__(self, url: str, token: str, entity_id: str = "", client: httpx.AsyncClient | None = None,
                 adb: str = "", adb_runner=run_adb, playlist: str = "", playlist_client: httpx.AsyncClient | None = None):
        self.url, self.token, self.preferred = url.rstrip("/"), token, entity_id.strip()
        self.enabled = bool(url and token)
        self._client = client or httpx.AsyncClient(timeout=TIMEOUT)
        self.adb = Adb(adb, adb_runner) if adb.strip() else None
        self.playlist = Playlist(playlist, playlist_client) if playlist.strip() else None
        self._jobs: set[asyncio.Task] = set()
        self.notify = None     # задаёт ядро: async (text) -> None — итог фонового поиска

    async def _pick_profile(self, package: str) -> None:
        """После запуска: если приложение спросило «Кто смотрит?», выбираем выделенный (текущий) аккаунт."""
        loop = asyncio.get_running_loop()
        end = loop.time() + PROFILE_WAIT
        while loop.time() < end:
            await asyncio.sleep(PROFILE_STEP)
            try:
                text = await self.adb.screen_text()
            except TVError:
                return
            if PROFILE_RE.search(text):
                await self.adb.keys("KEYCODE_DPAD_CENTER")
                log.info("телевизор: %s спросил профиль — выбран текущий", app_title(package))
                return

    async def press_button(self, patterns: tuple[str, ...], wait: float = 25.0, moves: int = 8,
                           name: str = "Продолжить") -> str:
        """Дождаться кнопки с надписью (например «Продолжить»), довести до неё фокус стрелками и нажать OK.
        По пути выбирает текущий профиль, если приложение спросило «Кто смотрит?». Возвращает надпись кнопки."""
        loop = asyncio.get_running_loop()
        end = loop.time() + wait
        steps = 0
        while loop.time() < end:
            await asyncio.sleep(1.2)
            try:
                nodes = await self.adb.ui()
            except TVError:
                continue
            text = " ".join(n["label"] for n in nodes)
            if PROFILE_RE.search(text):
                await self.adb.keys(NAV["ok"])
                continue
            target = find_button(nodes, patterns)
            if target is None:
                continue
            here = focused(nodes)
            if here is None:       # приложение не говорит, где фокус, — жмём OK, как на пульте
                await self.adb.keys(NAV["ok"])
                return target["label"]
            if (here is target or inside(center(target["box"]), here["box"])
                                     or inside(center(here["box"]), target["box"])):
                await self.adb.keys(NAV["ok"])
                return target["label"]
            if steps >= moves:
                break
            steps += 1
            await self.adb.keys(step_toward(here["box"], target["box"]))
        raise TVError(f"кнопка «{name}» на экране не появилась")

    async def open_search(self, package: str, query: str) -> None:
        """Поиск внутри приложения (Lampa, Qino принимают системный запрос поиска)."""
        target = ("-n", SEARCH_ACTIVITY[package]) if package in SEARCH_ACTIVITY else ("-p", package)
        # adb склеивает аргументы через пробел — запрос с пробелами передаём в кавычках
        out = await self.adb.shell("am", "start", "-a", "android.intent.action.SEARCH", *target, "--es", "query",
                                   shlex.quote(query))
        if "Error" in out:
            raise TVError(f"{app_title(package)} не открыл поиск")

    async def start_playing(self, package: str) -> str:
        """Карточка фильма открыта: нажать «Смотреть фильм» / «Продолжить», а если спросят «с места или
        сначала» — «Продолжить»."""
        label = await self.press_button(PLAY_BUTTONS, wait=25.0, name="Смотреть")
        with contextlib.suppress(TVError):
            await self.press_button(CONTINUE_AGAIN, wait=6.0, moves=4)
        log.info("телевизор: %s — нажата «%s»", app_title(package), label)
        # перед фильмом Иви крутит свой ролик с кнопкой «Пропустить»
        with contextlib.suppress(TVError):
            await self.press_button(SKIP_PROMO, wait=12.0, moves=4, name="Пропустить")
            log.info("телевизор: %s — ролик перед фильмом пропущен", app_title(package))
        return label

    async def _play_job(self, package: str) -> None:
        try:
            await self.start_playing(package)
        except TVError as e:
            await self._report(f"{app_title(package)}: фильм открыт, но не включился — {e}. Нажмите OK на пульте.")

    async def search_ivi(self, query: str, play: bool = True) -> str:
        """Найти фильм или сериал в Иви и открыть его карточку в приложении (ссылка /watch/<id> — его)."""
        q = " ".join(query.split())[:100]
        if not q:
            raise TVError("что искать: нужен query")
        if self.adb is None:
            raise TVError("поиск в Иви открывает карточку через ADB: задайте адрес телевизора JARVIS_TV_ADB")
        try:
            r = await self._client.get(IVI_SEARCH, params={"query": q, "app_version": "870", "from": "0", "to": "9"},
                                       timeout=SEARCH_TIMEOUT)
            r.raise_for_status()
            found = (r.json() or {}).get("result") or []
        except (httpx.HTTPError, ValueError) as e:
            raise TVError(f"поиск Иви не ответил: {type(e).__name__}") from e
        hit = next((x for x in found if x.get("id") and x.get("object_type") in ("video", "compilation")), None)
        if hit is None:
            raise TVError(f"в Иви не нашлось «{q}»")
        # по имени (hru): числовую ссылку приложение Иви у сериалов не открывает
        url = f"https://www.ivi.ru/watch/{hit.get('hru') or int(hit['id'])}"
        await self.adb.shell("am", "start", "-a", "android.intent.action.VIEW", "-d", url, "-p", "ru.ivi.client")
        job = asyncio.get_running_loop().create_task(
            self._play_job("ru.ivi.client") if play else self._pick_profile("ru.ivi.client"))
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        title = str(hit.get("title") or q)
        year = f", {hit['year']}" if hit.get("year") else ""
        return (f"Включаю в Иви «{title}»{year}." if play
                else f"Открыл в Иви: «{title}»{year}. Скажите «включи» — начнётся.")

    async def _wait_ui(self, ready, timeout: float = KP_WAIT) -> list[dict]:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            try:
                nodes = await self.adb.ui()
            except TVError as e:      # экран всё ещё в движении — снимок не успел; пробуем снова до срока
                if "не ответил" not in str(e) or loop.time() >= end:
                    raise
                nodes = []
            if ready(nodes):
                return nodes
            if loop.time() >= end:
                raise TVError("Кинопоиск не показал нужный экран вовремя")
            await asyncio.sleep(0.5)

    async def search_kinopoisk(self, query: str) -> str:
        """Набрать запрос на экранной клавиатуре Кинопоиска и открыть самую подходящую карточку."""
        typed = kp_typed(query)
        await self.adb.shell("am", "force-stop", KINOPOISK)   # известное начальное состояние — главная
        await self.adb.launch(KINOPOISK)
        await self._wait_ui(lambda ns: any(n["id"] == "searchButton" for n in ns))
        for _ in range(6):                                     # в боковое меню и вверх, до «Поиска»
            here = focused(await self.adb.ui()) or {"id": ""}
            if here["id"] == "searchButton":
                break
            await self.adb.keys(NAV["up"] if here["id"].endswith("Button") else NAV["left"])
        else:
            raise TVError("не нашёл кнопку поиска в Кинопоиске")
        await self.adb.keys(NAV["ok"])
        # фокус встаёт на пульсирующий микрофон, и пока он в фокусе, снимок экрана не делается —
        # сразу уводим фокус вправо, на клавиатуру
        await asyncio.sleep(KP_OPEN)
        await self.adb.keys(NAV["right"])
        nodes = await self._wait_ui(lambda ns: bool(kp_keyboard(ns)) and (focused(ns) or {}).get("label", "") != "")
        grid, here = kp_keyboard(nodes), focused(nodes)
        start = grid.get((here or {}).get("label", "").lower().replace("пробел", " "))
        if start is None:
            raise TVError("не нашёл клавиатуру Кинопоиска")
        for step in kp_moves(grid, start, typed):
            await self.adb.keys(*step)
        nodes = await self._wait_ui(lambda ns: bool(kp_cards(ns)), timeout=8)
        field = next((n["label"] for n in nodes if n["id"] == "searchTextView"), "")
        if kp_typed(field) != typed:
            raise TVError(f"запрос набрался неверно: «{field}»")
        # вниз — до ряда карточек, потом вбок — до лучшей по названию
        for _ in range(6):
            nodes = await self.adb.ui()
            cards = kp_cards(nodes)
            here = focused(nodes)
            if here in cards:
                break
            await self.adb.keys(NAV["down"])
        else:
            raise TVError("не добрался до результатов поиска")
        row = sorted((c for c in cards if c["box"][1] == here["box"][1]), key=lambda c: c["box"][0])
        titles = [c["label"] for c in row]                       # ряд «Фильмы и сериалы», не «Персоны»
        best = kp_best(query, titles)
        if best < 0:
            raise TVError(f"в Кинопоиске нет «{query}»; нашлось только: {', '.join(titles[:3])}")
        shift = best - row.index(here)
        if shift:
            await self.adb.keys(*([NAV["right"]] * shift if shift > 0 else [NAV["left"]] * -shift))
        await self.adb.keys(NAV["ok"])
        return titles[best]

    async def _kinopoisk_job(self, query: str, play: bool = True, then_lampa: bool = False) -> None:
        try:
            title = await self.search_kinopoisk(query)
            log.info("телевизор: Кинопоиск — открыта карточка «%s» по запросу «%s»", title, query)
            if play:
                await self.start_playing(KINOPOISK)
                await self._report(f"Кинопоиск: включил «{title}».")
            else:
                await self._report(f"Кинопоиск: открыл «{title}». Скажите «включи» — начнётся.")
        except TVError as e:
            log.warning("телевизор: поиск в Кинопоиске «%s» не удался: %s", query, e)
            if then_lampa:
                with contextlib.suppress(TVError):
                    await self.open_search(SEARCH_APPS["lampa"], query)
                    await self._report(f"«{query}» нет ни в Иви, ни в Кинопоиске — открыл поиск в Lampa, выберите вариант.")
                    return
            await self._report(f"Кинопоиск: «{query}» не открылся — {e}")

    # --- Qino и Lampa ----------------------------------------------------------------------------
    def _background(self, coro) -> None:
        job = asyncio.get_running_loop().create_task(coro)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def _wait_sound(self, *packages: str, ok_every: float = 0.0, until: float = PLAY_CHECK) -> bool:
        """Ждать, пока из приложения (или плеера) пойдёт звук. Диалог «Выбор плеера» Lampa — OK на выделенном."""
        loop = asyncio.get_running_loop()
        end, next_ok = loop.time() + until, loop.time() + ok_every if ok_every else None
        while loop.time() < end:
            await asyncio.sleep(2.0)
            with contextlib.suppress(TVError):
                if await self.adb.sounding(*packages):
                    return True
                if "Выбор плеера" in await self.adb.screen_text():
                    await self.adb.keys(NAV["ok"])
                    next_ok = None
                    continue
                if next_ok is not None and loop.time() >= next_ok and await self.adb.top_package() == tv_apps.LAMPA:
                    await self.adb.keys(NAV["ok"])           # список ещё грузился — нажимаем ещё раз
                    next_ok = loop.time() + ok_every
        return False

    async def _press(self, *keys: str, pause: float = 0.35) -> None:
        for k in keys:
            await self.adb.keys(NAV[k])
            await asyncio.sleep(pause)

    async def _qino_focus(self, point: tuple[int, int], what: str) -> None:
        if not tv_apps.qino_focused(await self.adb.pixel(*point)):
            raise TVError(f"в Qino не вышло добраться до {what}")

    async def qino_search(self, title: str) -> None:
        """Внутренний поиск Qino (его голосовой поиск видит не весь каталог): с главной к значку поиска,
        набор на экранной клавиатуре, первая карточка результатов. Каждый шаг сверяем по цвету фокуса."""
        typed = tv_apps.qino_typed(title)
        if not typed.strip():
            raise TVError("в Qino ищу по-русски: назовите фильм русскими словами")
        await self.adb.shell("am", "force-stop", tv_apps.QINO)            # известное начало — главная
        await self.adb.launch(tv_apps.QINO)
        await asyncio.sleep(QINO_COLD)
        for attempt in (1, 2):
            await self._press("up", "up", "left", "left", "left")
            if tv_apps.qino_focused(await self.adb.pixel(*tv_apps.QINO_SEARCH_ICON)):
                break
            await self._press("back")          # окно с рекламой поверх главной — закрываем
            await asyncio.sleep(1.5)
        await self._qino_focus(tv_apps.QINO_SEARCH_ICON, "поиска")
        await self._press("ok")
        await asyncio.sleep(2.0)
        await self._qino_focus(tv_apps.qino_key_point(0, 0), "клавиатуры")
        keys, row = tv_apps.qino_moves(typed)
        await self._press(*keys, pause=0.18)
        await asyncio.sleep(3.0)                                      # результаты подгружаются по мере набора
        await self._press(*(["down"] * (4 - row)), pause=0.5)
        await asyncio.sleep(0.8)
        await self._qino_focus(tv_apps.QINO_FIRST_RESULT, "результатов поиска (ничего не нашлось?)")
        await self._press("ok")
        await asyncio.sleep(QINO_CARD)

    async def qino_episode(self, season: int | None, episode: int | None) -> None:
        """На карточке сериала: вниз к сезонам, к нужному сезону, вниз к сериям, к нужной серии."""
        await self._press("down")
        await self._press(*(["left"] * 8), pause=0.15)
        await self._press(*(["right"] * ((season or 1) - 1)), pause=0.4)
        await asyncio.sleep(1.0)
        await self._press("down")
        await self._press(*(["left"] * 40), pause=0.08)
        await self._press(*(["right"] * ((episode or 1) - 1)), pause=0.3)

    async def play_qino(self, query: str, play: bool = True, hit: dict | None = None) -> str:
        """Qino: по ссылке из голосового поиска (точное название и год), иначе — внутренним поиском.
        Сезон и серия — с карточки. Возвращает название."""
        title, season, episode = tv_apps.split_episode(query)
        title, year = tv_apps.split_year(title)
        if hit is None and season is None and episode is None:
            with contextlib.suppress(TVError):
                hit = await self.find_qino(f"{title} {year}" if year else title)
        if hit is not None and season is None and episode is None:
            if not (await self.adb.shell("pidof", tv_apps.QINO, check=False)).strip():
                await self.adb.launch(tv_apps.QINO)
                await asyncio.sleep(QINO_COLD)
            await self.adb.shell(*tv_apps.qino_open_cmd(hit["link"]))
            await asyncio.sleep(QINO_CARD)
            name = f"«{hit['title']}»" + (f", {hit['year']}" if hit.get("year") else "")
        else:
            await self.qino_search(title)
            name = f"«{title}»"
        if season or episode:
            await self.qino_episode(season, episode)
            name += f", {season or 1} сезон, {episode or 1} серия"
        if not play:
            return name
        await self._press("ok")
        if not await self._wait_sound(tv_apps.QINO):
            raise TVError("карточка открыта, но видео не пошло")
        return name

    async def find_qino(self, query: str) -> dict | None:
        q, year = tv_apps.split_year(query)
        out = await self.adb.shell(tv_apps.qino_search_cmd(q), check=False, timeout=20)
        return tv_apps.qino_best(q, tv_apps.qino_rows(out), year)

    async def find_lampa(self, query: str) -> dict | None:
        q, season, episode = tv_apps.split_episode(query)
        q, part = tv_apps.split_part(q)
        q, year = tv_apps.split_year(q)
        series = True if (tv_apps.SERIES_RE.search(q) or season or episode) else None
        q = " ".join(tv_apps.SERIES_RE.sub(" ", q).split()) or q
        try:
            card = await tv_apps.tmdb_find(self._client, q, year, series, part=part)
        except (httpx.HTTPError, ValueError) as e:
            log.warning("телевизор: Wikidata не ответила: %s", e)
            return None
        if card is not None:
            card = card | {"season": season, "episode": episode}
        return card

    async def play_lampa(self, card: dict) -> None:
        """Lampa сразу на экране онлайн-источников MODS's (Filmix): первая строка → OK → плеер.
        Команду шлём в уже запущенную Lampa: при холодном запуске плагины ещё не загружены и экран пуст."""
        if not (await self.adb.shell("pidof", tv_apps.LAMPA, check=False)).strip():
            await self.adb.launch(tv_apps.LAMPA)
            await asyncio.sleep(LAMPA_LOAD)
        await self.adb.shell(*tv_apps.lampa_open_cmd(card))
        await asyncio.sleep(LAMPA_LIST)
        if card.get("episode") and (card.get("season") or 1) == 1:
            await self._press(*(["down"] * (card["episode"] - 1)), pause=0.3)
        await self.adb.keys(NAV["ok"])
        # успех — только плеер впереди и звук из него: сама Lampa тоже звучит (трейлеры в ленте)
        loop = asyncio.get_running_loop()
        end = loop.time() + PLAY_CHECK + 15
        while loop.time() < end:
            await asyncio.sleep(2.0)
            with contextlib.suppress(TVError):
                top = await self.adb.top_package()
                if top in tv_apps.PLAYERS:
                    if await self.adb.sounding(top):
                        return
                    continue
                if top == tv_apps.LAMPA and "Выбор плеера" in await self.adb.screen_text():
                    await self.adb.keys(NAV["ok"])          # MX Player — первый в списке и выделен
        top = await self.adb.top_package()
        if top in tv_apps.PLAYERS:
            raise TVError("плеер открылся, но видео не пошло (источник не отдаёт поток)")
        raise TVError("видео не пошло: у источника нет этого фильма или он заблокирован — выберите озвучку пультом")

    async def _app_job(self, where: str, query: str, play: bool, found: dict | None = None) -> None:
        """Фоном: Qino или Lampa. Итог — уведомлением."""
        try:
            if where == "qino":
                name = await self.play_qino(query, play, found)
                await self._report(f"Qino: {'включил' if play else 'открыл'} {name}.")
            else:
                card = found or await self.find_lampa(query)
                if card is None:
                    await self.open_search(tv_apps.LAMPA, query)
                    await self._report(f"Lampa: не нашёл «{query}» в каталоге — открыл поиск, выберите вариант.")
                    return
                await self.play_lampa(card)
                extra = ""
                if (card.get("season") or 1) > 1:
                    extra = f" (сезон {card['season']} выберите в «Фильтре» — пока включаю 1-й)"
                await self._report(f"Lampa: включил «{card['title']}»" + (f", {card['year']}" if card.get("year") else "")
                                   + extra + ".")
        except TVError as e:
            log.warning("телевизор: %s «%s»: %s", where, query, e)
            await self._report(f"{'Qino' if where == 'qino' else 'Lampa'}: «{query}» не включился — {e}")

    async def _fallback_job(self, query: str, play: bool) -> None:
        """Иви не нашёл: Кинопоиск → Qino → Lampa, пока где-то не включится."""
        title = tv_apps.split_episode(query)[0]
        if kp_typed(title) and title == query:
            try:
                name = await self.search_kinopoisk(query)
                if play:
                    await self.start_playing(KINOPOISK)
                await self._report(f"Кинопоиск: {'включил' if play else 'открыл'} «{name}».")
                return
            except TVError as e:
                log.info("телевизор: в Кинопоиске «%s» не вышло: %s", query, e)
        try:
            name = await self.play_qino(query, play)
            await self._report(f"Qino: {'включил' if play else 'открыл'} {name}.")
            return
        except TVError as e:
            log.info("телевизор: в Qino «%s» не вышло: %s", query, e)
        card = await self.find_lampa(query)
        await self._app_job("lampa", query, play, card)

    async def playing_apps(self) -> list[str]:
        """Что на телевизоре сейчас играет: медиасессии в состоянии PLAYING и приложения, из которых идёт звук."""
        out = await self.adb.shell("dumpsys", "media_session", check=False)
        apps, pkg = [], ""
        for line in out.splitlines():
            m = re.search(r"package=([\w.]+)", line)
            if m:
                pkg = m[1]
            if "state=PlaybackState {state=PLAYING" in line and pkg and pkg not in apps:
                apps.append(pkg)
        top = await self.adb.top_package()
        if top and top not in apps and await self.adb.sounding(top):
            apps.append(top)
        return apps

    async def stop_video(self, leave: bool = True) -> str:
        """Остановить фильм: пауза через медиасессию (её понимают все, «стоп» — нет), у кого её нет — кнопкой
        паузы; leave — ещё и выйти на главный экран (место просмотра приложение запомнит). Затем проверяем."""
        before = await self.playing_apps()
        if not before:
            if leave:
                await self.adb.keys("KEYCODE_HOME")
            return "На телевизоре сейчас ничего не играет." + (" Вышел на главный экран." if leave else "")
        await self.adb.shell("cmd", "media_session", "dispatch", "pause", check=False)
        await asyncio.sleep(1.0)
        if await self.playing_apps():
            await self.adb.keys("KEYCODE_MEDIA_PAUSE")
            await asyncio.sleep(1.0)
        if leave:
            await self.adb.keys("KEYCODE_HOME")
            await asyncio.sleep(1.5)
        still = await self.playing_apps()
        if still:
            raise TVError(f"не остановилось: всё ещё играет {', '.join(app_title(a) for a in still)}")
        names = ", ".join(app_title(a) for a in before)
        return f"Остановил {names}" + (" и вышел на главный экран — место просмотра сохранится." if leave else " — на паузе.")

    async def _report(self, text: str) -> None:
        """Итог фоновой работы на ТВ — владельцу (уведомлением), раз ответ голосом уже прозвучал."""
        if self.notify is not None:
            try:
                await self.notify(text)
            except Exception as e:  # noqa: BLE001 — уведомление не должно ронять поиск
                log.warning("телевизор: уведомление не ушло: %s", e)

    async def launch_app(self, raw: str, entity_id: str = "") -> tuple[str, str]:
        """Открыть приложение: по пакету через ADB, если он настроен, иначе ссылкой через Android TV Remote."""
        resolved = resolve_app(raw)
        if not resolved:
            raise TVError(f"не знаю приложение «{raw}»; назовите YouTube, Кинопоиск, Иви, Qino, Perfect Player, "
                          "Lampa, VK Видео, Rutube, Okko, Wink или ссылку https://")
        title, activity = resolved
        package = PACKAGES.get(title) or (activity if PACKAGE_RE.fullmatch(activity) else "")
        if self.adb is not None and title == "YouTube":
            with contextlib.suppress(TVError):
                package = await self.adb.youtube_app()
        if self.adb is not None and package:
            await self.adb.launch(package)
            if package in PROFILE_APPS:   # ответ не ждёт: профиль выбирается в фоне
                job = asyncio.get_running_loop().create_task(self._pick_profile(package))
                self._jobs.add(job)
                job.add_done_callback(self._jobs.discard)
            return title, package
        eid = entity_id or (await self.find_entity())["entity_id"]
        await self._rest("POST", "/api/services/remote/turn_on", json={"entity_id": eid, "activity": activity})
        return title, activity

    async def _rest(self, method: str, path: str, **kw):
        if not self.enabled:
            raise TVError("Home Assistant не подключён")
        try:
            r = await self._client.request(
                method, self.url + path, headers={"Authorization": f"Bearer {self.token}"}, **kw,
            )
        except httpx.HTTPError as e:
            raise TVError(f"Home Assistant недоступен: {e}") from e
        if r.status_code >= 400:
            raise TVError(f"Home Assistant ответил {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else None

    async def find_entity(self) -> dict:
        """Найти сущность remote.* телевизора Android TV (исключая пустые ИК-заглушки supported_features=0)."""
        if self.preferred:
            st = await self._rest("GET", f"/api/states/{self.preferred}")
            if not st:
                raise TVError(f"сущность телевизора {self.preferred} не найдена")
            return st
        states = await self._rest("GET", "/api/states") or []
        remotes = [
            s for s in states
            if str(s.get("entity_id", "")).startswith("remote.")
            and int((s.get("attributes") or {}).get("supported_features") or 0) > 0
        ]
        if not remotes:
            raise TVError(
                "Телевизор Android TV ещё не сопряжён в Home Assistant (нужна интеграция Android TV Remote)."
            )
        # Предпочитаем тот, у которого в имени есть tv / телевизор или атрибут current_activity
        remotes.sort(key=lambda s: (
            "current_activity" not in (s.get("attributes") or {}),
            not bool(re.search(r"tv|тв|телевиз|mi", (s.get("attributes") or {}).get("friendly_name", "") + s["entity_id"], re.I)),
        ))
        return remotes[0]

    async def call(self, args: dict) -> str:
        action = str(args.get("action") or "").strip()
        st = await self.find_entity()
        eid = st["entity_id"]
        attrs = st.get("attributes") or {}
        name = attrs.get("friendly_name") or "Телевизор"
        if st.get("state") == "unavailable":
            raise TVError(f"{name} сейчас не в сети")

        if action == "status":
            on = st.get("state") == "on"
            act = app_title(str(attrs.get("current_activity") or ""))
            return f"{name}: {'включён' if on else 'выключен'}" + (f", открыто: {act}." if on and act else ".")

        if action == "power_on":
            await self._rest("POST", "/api/services/remote/turn_on", json={"entity_id": eid})
            return "Включил телевизор."

        if action == "power_off":
            await self._rest("POST", "/api/services/remote/turn_off", json={"entity_id": eid})
            return "Выключил телевизор."

        if action == "key" and str(args.get("key") or "").strip() in ("stop", "pause") and self.adb is not None:
            # «Стоп» многие приложения (Иви, Кинопоиск) не понимают — только паузу; и ответ — после проверки
            return await self.stop_video(leave=str(args.get("key")).strip() == "stop")

        if action == "stop_video":
            if self.adb is None:
                raise TVError("остановить фильм наверняка можно через ADB: задайте адрес телевизора JARVIS_TV_ADB")
            return await self.stop_video(leave=args.get("leave") is not False)

        if action == "key":
            k = str(args.get("key") or "").strip()
            cmd = KEYS.get(k)
            if not cmd:
                raise TVError(f"неизвестная кнопка: {k}")
            repeats = max(1, min(15, int(args.get("repeats") or 1)))
            payload: dict = {"entity_id": eid, "command": cmd}
            if repeats > 1:
                payload["num_repeats"] = repeats
                payload["delay_secs"] = 0.15
            await self._rest("POST", "/api/services/remote/send_command", json=payload)
            return "Готово."

        if action == "app":
            title, _ = await self.launch_app(str(args.get("app") or "").strip(), eid)
            return f"Открыл {title} на телевизоре."

        if action == "channel":
            name = " ".join(str(args.get("name") or "").split())[:80]
            label = ""
            if name and not args.get("number"):
                if self.playlist is None:
                    raise TVError("чтобы включать каналы по названию, укажите в настройках ссылку на плейлист "
                                  "Perfect Player (JARVIS_TV_PLAYLIST)")
                number, label = await self.playlist.find(name)
            else:
                try:
                    number = int(args.get("number"))
                except (TypeError, ValueError):
                    number = 0
            if not 1 <= number <= 9999:
                raise TVError("номер канала — число от 1 до 9999 или название канала (name)")
            if self.adb is None:
                raise TVError("канал по номеру включается через ADB: задайте адрес телевизора JARVIS_TV_ADB")
            if attrs.get("current_activity") != CHANNELS_APP:   # набранный номер должен попасть в Perfect Player
                await self.adb.launch(CHANNELS_APP)
                await asyncio.sleep(CHANNEL_WAIT)
            await self.adb.keys(*(f"KEYCODE_{d}" for d in str(number)))
            return f"Включаю {label}." if label else f"Включаю канал {number}."

        if action == "search":
            where = str(args.get("app") or "").strip().lower()
            play = args.get("play") is not False
            auto = where in ("", "auto", "везде")
            query = " ".join(str(args.get("query") or "").split())[:100]
            if where in SEARCH_APPS:
                if self.adb is None:
                    raise TVError("поиск в приложениях работает через ADB: задайте адрес телевизора JARVIS_TV_ADB")
                if not query:
                    raise TVError("что искать: нужен query")
                if SEARCH_APPS[where] == tv_apps.QINO:
                    self._background(self._app_job("qino", query, play))
                    return f"Ищу в Qino «{query}» — {'включится' if play else 'откроется'} на телевизоре меньше чем через минуту."
                card = await self.find_lampa(query)
                if card is None or not play:
                    await self.open_search(tv_apps.LAMPA, query)
                    return f"Открыл поиск «{query}» в Lampa — выберите вариант."
                self._background(self._app_job("lampa", query, play, card))
                year = f", {card['year']}" if card.get("year") else ""
                return f"Включаю в Lampa «{card['title']}»{year} — начнётся секунд через двадцать."
            if where in ("кинопоиск", "kinopoisk"):
                if self.adb is None:
                    raise TVError("поиск в Кинопоиске работает через ADB: задайте адрес телевизора JARVIS_TV_ADB")
                if not kp_typed(query):
                    raise TVError("в Кинопоиске ищу по-русски: назовите фильм русскими словами")
                # набор на экранной клавиатуре занимает полминуты — отвечаем сразу, ищем в фоне
                job = asyncio.get_running_loop().create_task(self._kinopoisk_job(query, play))
                self._jobs.add(job)
                job.add_done_callback(self._jobs.discard)
                return f"Ищу в Кинопоиске «{query}» — {'включится' if play else 'откроется'} на телевизоре меньше чем через минуту."
            try:
                return await self.search_ivi(query, play)
            except TVError as e:
                # в Иви нет — пробуем Кинопоиск сами, а не переспрашиваем
                if "не нашлось" not in str(e) or self.adb is None:
                    raise
                if not auto:
                    if not kp_typed(query):
                        raise
                    self._background(self._kinopoisk_job(query, play))
                    return f"В Иви «{query}» нет — ищу в Кинопоиске, откроется на телевизоре через полминуты."
                self._background(self._fallback_job(query, play))
                return f"В Иви «{query}» нет — ищу в Кинопоиске, Qino и Lampa, включится на телевизоре в течение минуты."

        if action == "volume":
            if self.adb is None:
                raise TVError("точная громкость работает через ADB: задайте адрес телевизора JARVIS_TV_ADB")
            value = args.get("value")
            level, top = await self.adb.volume(None if value is None else int(value))
            pct = round(level * 100 / top)
            return f"Громкость телевизора — {pct}%." if value is None else f"Поставил громкость телевизора на {pct}%."

        if action == "youtube":
            query = str(args.get("query") or "")
            want_channel = bool(args.get("channel")) or bool(re.search(r"(?i)\bканал", query))
            if want_channel:
                url, label = await search_youtube_channel(query)
                label = f"канал {label}"
            else:
                url, label = await search_youtube_url(query)
            if self.adb is not None:
                with contextlib.suppress(TVError):
                    await self.adb.open_url(url, await self.adb.youtube_app())
                    return f"Включил на телевизоре: {label}."
            await self._rest("POST", "/api/services/remote/turn_on", json={"entity_id": eid, "activity": url})
            return f"Включил на телевизоре: {label}."

        raise TVError(f"неизвестное действие: {action}")
