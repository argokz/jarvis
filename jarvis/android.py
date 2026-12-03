"""Android-устройства по ADB (планшет, телефон): ассистент видит экран и управляет им как человек.

Устройства задаёт JARVIS_ANDROID: «Планшет=100.101.102.103:5555; Телефон=192.168.0.7:5555». На устройстве
один раз включают отладку по сети (по USB: `adb tcpip 5555`, или «Беспроводная отладка» в настройках).

Ассистент получает снимок экрана (уменьшенный, JPEG) и список элементов интерфейса с координатами — и жмёт,
проводит, вводит текст, открывает приложения. Координаты в командах — в пикселях последнего снимка: модуль
сам переводит их в пиксели экрана, так модель не путается в масштабе.
"""
from __future__ import annotations

import asyncio
import base64
import re
import shlex
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

ADB_TIMEOUT = 20.0
SHOT_MAX = 1280                 # длинная сторона снимка для модели: мелкий текст ещё читается
PACKAGE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+")
BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
KEYS = {
    "back": "KEYCODE_BACK", "home": "KEYCODE_HOME", "recents": "KEYCODE_APP_SWITCH", "enter": "KEYCODE_ENTER",
    "delete": "KEYCODE_DEL", "tab": "KEYCODE_TAB", "search": "KEYCODE_SEARCH", "menu": "KEYCODE_MENU",
    "power": "KEYCODE_POWER", "wake": "KEYCODE_WAKEUP", "sleep": "KEYCODE_SLEEP",
    "volume_up": "KEYCODE_VOLUME_UP", "volume_down": "KEYCODE_VOLUME_DOWN", "mute": "KEYCODE_VOLUME_MUTE",
    "play_pause": "KEYCODE_MEDIA_PLAY_PAUSE", "next": "KEYCODE_MEDIA_NEXT", "previous": "KEYCODE_MEDIA_PREVIOUS",
}


class AndroidError(Exception):
    pass


def parse_devices(raw: str) -> dict[str, str]:
    """«Планшет=1.2.3.4:5555; Телефон=1.2.3.5» → {"Планшет": "1.2.3.4:5555", "Телефон": "1.2.3.5:5555"}."""
    out: dict[str, str] = {}
    for part in re.split(r"[;\n]", raw or ""):
        name, _, host = part.partition("=")
        name, host = name.strip(), host.strip()
        if name and host:
            out[name] = host if ":" in host else f"{host}:5555"
    return out


async def run(*args: str, timeout: float = ADB_TIMEOUT, data: bytes | None = None) -> tuple[int, bytes]:
    """Команда adb или ffmpeg; вывод — байты (снимок экрана — двоичный)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError as e:
        raise AndroidError(f"на компьютере нет {args[0]}") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout)
    except TimeoutError as e:
        proc.kill()
        raise AndroidError(f"{args[0]} не ответил за {timeout:.0f} с") from e
    return proc.returncode or 0, out if proc.returncode == 0 else (out + err)


def text_arg(text: str) -> str:
    """Текст для `input text`: пробел — %s, спецсимволы оболочки — в кавычках. Кириллицу input text не умеет."""
    if any(ord(c) > 127 for c in text):
        raise AndroidError("ввод не латиницы по ADB не поддерживается: наберите голосом (кнопка микрофона "
                           "на клавиатуре) или латиницей")
    return shlex.quote(text.replace("%", "\\%").replace(" ", "%s"))


@dataclass
class Element:
    label: str
    kind: str
    x: int
    y: int


def parse_ui(xml: str, scale: float = 1.0, limit: int = 120) -> list[Element]:
    """Дамп uiautomator → видимые элементы с подписью или нажимаемые; центр — в пикселях снимка."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    out: list[Element] = []
    for n in root.iter("node"):
        a = n.attrib
        label = (a.get("text") or a.get("content-desc") or "").strip()
        clickable = a.get("clickable") == "true" or a.get("checkable") == "true"
        if not label and not clickable:
            continue
        m = BOUNDS_RE.fullmatch(a.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        if x2 <= x1 or y2 <= y1:
            continue
        if not label:
            rid = a.get("resource-id", "").rsplit("/", 1)[-1]
            label = rid.replace("_", " ") or "(без подписи)"
        cls = a.get("class", "").rsplit(".", 1)[-1]
        kind = ("поле" if "EditText" in cls else "переключатель" if a.get("checkable") == "true"
                else "кнопка" if clickable else "текст")
        if a.get("checked") == "true":
            kind += ", вкл"
        out.append(Element(label[:80], kind, round((x1 + x2) / 2 * scale), round((y1 + y2) / 2 * scale)))
        if len(out) >= limit:
            break
    return out


@dataclass
class Device:
    name: str
    host: str
    runner: object = run
    scale: float = 1.0                      # снимок / экран: координаты модели делим на него
    size: tuple[int, int] = (0, 0)
    _connected: bool = field(default=False, repr=False)

    async def adb(self, *cmd: str, timeout: float = ADB_TIMEOUT) -> bytes:
        for attempt in (1, 2):
            if not self._connected:
                _, out = await self.runner("adb", "connect", self.host, timeout=10)
                text = out.decode(errors="replace").lower()
                if "connected to" not in text:
                    raise AndroidError(f"нет связи с «{self.name}» по ADB ({self.host}): {text.strip()[:120]}. "
                                       "Включите на устройстве отладку по сети")
                self._connected = True
            code, out = await self.runner("adb", "-s", self.host, *cmd, timeout=timeout)
            low = out.decode(errors="replace").lower()
            if "unauthorized" in low:
                self._connected = False
                raise AndroidError(f"«{self.name}» не разрешило отладку с этого компьютера: подтвердите запрос на экране")
            if code != 0 and attempt == 1 and any(w in low for w in ("offline", "not found", "closed", "no devices")):
                self._connected = False
                continue
            if code != 0:
                raise AndroidError(f"ADB: {low.strip()[:150]}")
            return out
        raise AndroidError(f"нет связи с «{self.name}» по ADB")

    async def shell(self, cmd: str, timeout: float = ADB_TIMEOUT) -> str:
        return (await self.adb("shell", cmd, timeout=timeout)).decode(errors="replace")

    async def screen(self) -> tuple[bytes, list[Element], str]:
        """Снимок (JPEG, длинная сторона ≤ SHOT_MAX), элементы интерфейса и что на переднем плане."""
        png = await self.adb("exec-out", "screencap", "-p", timeout=30)
        if not png.startswith(b"\x89PNG"):
            raise AndroidError("снимок экрана не получился (экран защищён или устройство спит)")
        w, h = int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
        self.size = (w, h)
        self.scale = min(1.0, SHOT_MAX / max(w, h, 1))
        tw, th = max(2, round(w * self.scale / 2) * 2), max(2, round(h * self.scale / 2) * 2)
        code, jpg = await self.runner("ffmpeg", "-loglevel", "error", "-f", "png_pipe", "-i", "-",
                                      "-vf", f"scale={tw}:{th}", "-q:v", "4", "-f", "mjpeg", "-", data=png, timeout=20)
        if code != 0 or not jpg.startswith(b"\xff\xd8"):
            raise AndroidError("не удалось сжать снимок экрана (ffmpeg)")
        xml = await self.shell("uiautomator dump /sdcard/.jarvis_ui.xml >/dev/null 2>&1; cat /sdcard/.jarvis_ui.xml",
                               timeout=25)
        focus = await self.shell("dumpsys window | grep -m1 mCurrentFocus")
        app = (re.search(r"\{\S+ \S+ ([^/\s}]+)", focus) or [None, ""])[1]
        return jpg, parse_ui(xml[xml.find("<?xml"):] if "<?xml" in xml else xml, self.scale), app

    def point(self, x: float, y: float) -> tuple[int, int]:
        """Координаты снимка → экран."""
        return round(float(x) / self.scale), round(float(y) / self.scale)

    async def apps(self) -> list[str]:
        out = await self.shell("cmd package query-activities --brief -a android.intent.action.MAIN "
                               "-c android.intent.category.LAUNCHER")
        return sorted({line.strip().split("/")[0] for line in out.splitlines() if "/" in line})

    async def open(self, app: str) -> str:
        app = app.strip()
        pkg = app if PACKAGE_RE.fullmatch(app) else ""
        if not pkg:
            found = [p for p in await self.apps() if app.lower().replace(" ", "") in p.lower()]
            if not found:
                raise AndroidError(f"не нашёл приложение «{app}»: посмотрите список (action apps) и дайте пакет")
            pkg = min(found, key=len)
        out = await self.shell(f"monkey -p {shlex.quote(pkg)} -c android.intent.category.LAUNCHER 1")
        if "no activities found" in out.lower():
            raise AndroidError(f"у {pkg} нет экрана запуска")
        return pkg


TOOL_SCREEN = {
    "name": "android_screen",
    "description": "Посмотреть экран Android-устройства (планшет, телефон): снимок, список элементов с координатами "
                   "центра и приложение на переднем плане. Координаты — в пикселях этого снимка; их и передавайте "
                   "в android_control. device — имя устройства (пусто — первое).",
    "input_schema": {"type": "object", "properties": {"device": {"type": "string"}}},
}
TOOL_CONTROL = {
    "name": "android_control",
    "description": "Управлять Android-устройством. action: tap (x, y), long_press (x, y), swipe (x, y, x2, y2, ms), "
                   "text (text — только латиница/цифры; кириллицу вводите голосом), key (key: " + ", ".join(KEYS) + "), "
                   "open (app — пакет или часть его имени, например youtube), apps (список приложений), "
                   "wake (включить экран и снять блокировку без пароля), info (батарея, экран, приложение). "
                   "Координаты — из последнего android_screen. После действия посмотрите экран снова, "
                   "если важен результат.",
    "input_schema": {"type": "object", "properties": {
        "device": {"type": "string"}, "action": {"type": "string"},
        "x": {"type": "number"}, "y": {"type": "number"}, "x2": {"type": "number"}, "y2": {"type": "number"},
        "ms": {"type": "number"}, "text": {"type": "string"}, "key": {"type": "string"}, "app": {"type": "string"},
    }, "required": ["action"]},
}


class Android:
    """Все устройства из настроек; ассистент выбирает по имени."""

    def __init__(self, raw: str, runner=run):
        self.devices = {name: Device(name, host, runner) for name, host in parse_devices(raw).items()}

    @property
    def enabled(self) -> bool:
        return bool(self.devices)

    def pick(self, name: str = "") -> Device:
        if not self.devices:
            raise AndroidError("Android-устройства не настроены (JARVIS_ANDROID)")
        name = (name or "").strip().lower()
        if not name:
            return next(iter(self.devices.values()))
        for key, dev in self.devices.items():
            if name in key.lower() or key.lower() in name:
                return dev
        raise AndroidError(f"нет устройства «{name}»; есть: {', '.join(self.devices)}")

    async def screen(self, args: dict) -> dict:
        dev = self.pick(str(args.get("device", "")))
        jpg, items, app = await dev.screen()
        w, h = round(dev.size[0] * dev.scale), round(dev.size[1] * dev.scale)
        lines = [f"«{dev.name}», снимок {w}×{h}, на переднем плане: {app or 'неизвестно'}. Элементы (x,y — центр):"]
        lines += [f"- {e.label} [{e.kind}] @{e.x},{e.y}" for e in items] or ["- (элементов не видно — ориентируйтесь по снимку)"]
        return {"content": [{"type": "image", "data": base64.b64encode(jpg).decode(), "mimeType": "image/jpeg"},
                            {"type": "text", "text": "\n".join(lines)}]}

    async def control(self, args: dict) -> str:
        dev = self.pick(str(args.get("device", "")))
        action = str(args.get("action", "")).strip().lower()
        num = lambda k: float(args[k]) if args.get(k) is not None else None  # noqa: E731
        if action in ("tap", "long_press"):
            if num("x") is None or num("y") is None:
                raise AndroidError("нужны x и y из android_screen")
            if dev.scale == 1.0 and dev.size == (0, 0):
                await dev.screen()   # без снимка масштаб неизвестен — снимаем, чтобы координаты совпали
            x, y = dev.point(num("x"), num("y"))
            if action == "tap":
                await dev.shell(f"input tap {x} {y}")
            else:
                await dev.shell(f"input swipe {x} {y} {x} {y} 700")
            return f"Нажал {x},{y} на «{dev.name}»."
        if action == "swipe":
            if None in (num("x"), num("y"), num("x2"), num("y2")):
                raise AndroidError("нужны x, y, x2, y2")
            x, y = dev.point(num("x"), num("y"))
            x2, y2 = dev.point(num("x2"), num("y2"))
            ms = int(num("ms") or 300)
            await dev.shell(f"input swipe {x} {y} {x2} {y2} {max(50, min(ms, 5000))}")
            return f"Провёл от {x},{y} к {x2},{y2}."
        if action == "text":
            text = str(args.get("text", ""))
            await dev.shell(f"input text {text_arg(text)}")
            return f"Ввёл «{text}»."
        if action == "key":
            key = str(args.get("key", "")).strip().lower()
            if key not in KEYS:
                raise AndroidError(f"нет кнопки «{key}»; есть: {', '.join(KEYS)}")
            await dev.shell(f"input keyevent {KEYS[key]}")
            return f"Нажал {key}."
        if action == "open":
            pkg = await dev.open(str(args.get("app", "")))
            return f"Открыл {pkg} на «{dev.name}»."
        if action == "apps":
            return "Приложения: " + ", ".join(await dev.apps())
        if action == "wake":
            await dev.shell("input keyevent KEYCODE_WAKEUP")
            await asyncio.sleep(0.4)
            await dev.shell("wm dismiss-keyguard")
            return f"Экран «{dev.name}» включён (если стоит пароль или PIN — его вводит человек)."
        if action == "info":
            out = await dev.shell("dumpsys battery | grep -E 'level|AC powered|USB powered'; "
                                  "dumpsys power | grep -m1 mWakefulness=; dumpsys window | grep -m1 mCurrentFocus")
            return f"«{dev.name}»: " + "; ".join(line.strip() for line in out.splitlines() if line.strip())
        raise AndroidError(f"неизвестное действие «{action}»")
