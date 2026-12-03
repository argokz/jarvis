"""Управление IP-камерой HiChip (Hipcam, приложение CamPro) через её CGI: поворот, позиции, ночной режим,
переворот, яркость, перезагрузка.

Поворот — ptzctrl.cgi: шаг (-step=1) или движение до «стоп» (-step=0, для кнопки «держать»). Позиции —
preset.cgi. Логин и пароль — те же, что для RTSP; камера принимает Basic.
"""
from __future__ import annotations

import re

import httpx

INFRARED = {"auto": "авто", "open": "всегда вкл", "close": "выкл"}
MOVES = {"left": "влево", "right": "вправо", "up": "вверх", "down": "вниз", "home": "в исходное положение",
         "stop": "стоп"}
SPEED = 45


class CameraControlError(Exception):
    pass


def parse_vars(text: str) -> dict[str, str]:
    """`var flip="on";` → {"flip": "on"}."""
    return {m.group(1): m.group(2) for m in re.finditer(r'var\s+(\w+)\s*=\s*"?([^";]*)"?\s*;', text)}


class HiChip:
    def __init__(self, host: str, user: str, password: str, client: httpx.AsyncClient | None = None):
        self.base = f"http://{host}/web/cgi-bin/hi3510"
        self.auth = httpx.BasicAuth(user, password)
        self._client = client

    async def _get(self, path: str, params: dict | None = None) -> str:
        client = self._client or httpx.AsyncClient(timeout=8)
        try:
            r = await client.get(f"{self.base}/{path}", params=params, auth=self.auth)
        except httpx.HTTPError as e:
            raise CameraControlError("камера не отвечает") from e
        finally:
            if self._client is None:
                await client.aclose()
        if r.status_code == 401:
            raise CameraControlError("камера не приняла логин или пароль")
        if r.status_code == 404:
            raise CameraControlError("камера этого не умеет")
        if r.status_code != 200 or "[error]" in r.text.lower():
            raise CameraControlError(f"камера ответила: {r.text.strip()[:80]}")
        return r.text

    async def move(self, direction: str, hold: bool = False) -> None:
        """Повернуть на шаг; hold — двигаться, пока не придёт move("stop") (кнопку держат)."""
        if direction not in MOVES:
            raise CameraControlError(f"повернуть можно: {', '.join(MOVES)}")
        step = "0" if hold or direction in ("stop", "home") else "1"
        await self._get("ptzctrl.cgi", {"-step": step, "-act": direction, "-speed": str(SPEED)})

    async def preset(self, action: str, number: int) -> None:
        """Запомнить (set) или вернуться (goto) к позиции 1–8."""
        if action not in ("set", "goto"):
            raise CameraControlError("позиция: set — запомнить, goto — вернуться")
        if not 1 <= int(number) <= 8:
            raise CameraControlError("номер позиции — от 1 до 8")
        await self._get("preset.cgi", {"-act": action, "-status": "1", "-number": str(int(number) - 1)})

    async def state(self) -> dict:
        img = parse_vars(await self._get("param.cgi", {"cmd": "getimageattr"}))
        ir = parse_vars(await self._get("param.cgi", {"cmd": "getinfrared"}))
        try:
            audio = parse_vars(await self._get("param.cgi", {"cmd": "getaudioflag"})).get("audioflag", "")
        except CameraControlError:
            audio = ""                                     # у камеры нет микрофона
        return {
            "audio": audio == "1" if audio else None,
            "infrared": ir.get("infraredstat", ""),
            "flip": img.get("flip") == "on",
            "mirror": img.get("mirror") == "on",
            "brightness": int(img.get("brightness") or 128),
        }

    async def set(self, key: str, value) -> dict:
        if key == "infrared":
            if value not in INFRARED:
                raise CameraControlError("ночной режим: auto, open или close")
            await self._get("param.cgi", {"cmd": "setinfrared", "-infraredstat": value})
        elif key in ("flip", "mirror"):
            await self._get("param.cgi", {"cmd": "setimageattr", f"-{key}": "on" if value else "off"})
        elif key == "brightness":
            try:
                v = max(0, min(255, int(value)))
            except (TypeError, ValueError) as e:
                raise CameraControlError("яркость — число от 0 до 255") from e
            await self._get("param.cgi", {"cmd": "setimageattr", "-brightness": str(v)})
        elif key == "audio":                               # микрофон камеры: звук в потоке и в записи
            on = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "on")
            await self._get("param.cgi", {"cmd": "setaudioflag", "-audioflag": "1" if on else "0"})
        elif key == "move":
            await self.move(str(value))
            return {"moved": value}
        elif key in ("move_hold", "move_start"):
            await self.move(str(value), hold=True)
            return {"moving": value}
        elif key in ("preset_set", "preset_goto"):
            await self.preset(key.split("_")[1], int(value or 1))
            return {key: int(value or 1)}
        elif key == "reboot":
            await self._get("sysreboot.cgi")
            return {"rebooting": True}
        else:
            raise CameraControlError(f"нет настройки «{key}»")
        return await self.state()
