"""Камеры голосом и в чате — один инструмент «camera» для быстрого роутера и агента.

«Покажи камеру», «влево», «вправо», «покажи записи», «включи звук камеры», «сделай снимок», «выключи
микрофон камеры», «ночная подсветка», «вернись на позицию 2». Показ на экране — событие ленты {type: show}:
его ловит приложение (окно ПК выходит вперёд, на телефоне — если приложение открыто).
Результат — короткая фраза, её остаётся произнести.
"""
from __future__ import annotations

import contextlib
import time
from pathlib import Path

from . import cameras as cameras_mod
from . import hichip

log = __import__("logging").getLogger("jarvis.camvoice")

ACTIONS = {
    "show": "показать камеру на экране", "hide": "закрыть показ", "recordings": "показать записи",
    "left": "повернуть влево", "right": "вправо", "up": "вверх", "down": "вниз", "home": "в исходное положение",
    "sound_on": "включить звук камеры на экране", "sound_off": "выключить звук",
    "mic_on": "включить микрофон камеры", "mic_off": "выключить микрофон камеры",
    "snapshot": "сделать снимок", "night_on": "включить ночную подсветку", "night_off": "выключить подсветку",
    "night_auto": "подсветка — авто", "preset": "вернуться к позиции (number 1–8)",
}
TOOL = {
    "name": "camera",
    "description": "Камеры видеонаблюдения: action — " + "; ".join(f"{k} — {v}" for k, v in ACTIONS.items())
                   + ". camera — имя камеры (пусто — основная IP-камера). device — на каком экране показать "
                     "(«телевизор», «планшет», «телефон», «компьютер»; пусто — экран, с которого спросили, или компьютер).",
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)}, "camera": {"type": "string"},
        "device": {"type": "string"}, "number": {"type": "integer"},
    }, "required": ["action"]},
}
TV_WORDS = __import__("re").compile(r"телев|\bтв\b|\btv\b", __import__("re").I)
TV_REPEAT = (6.0, 6.0)      # запущенное приложение подключается к ядру за несколько секунд
MOVES = {"left": "влево", "right": "вправо", "up": "вверх", "down": "вниз", "home": "в исходное положение"}


class CameraVoice:
    def __init__(self, cams: cameras_mod.Cameras, recorder, publish, probe=None, clock=time.time):
        self.cams, self.rec, self.publish = cams, recorder, publish
        self._probe = probe or cameras_mod.probe
        self._clock = clock
        # «на телевизоре»: ядро само открывает Jarvis на ТВ (по ADB) — async () -> bool «пришлось запускать»
        self.wake_tv = None
        self._tasks: set = set()

    @property
    def enabled(self) -> bool:
        return bool(self.cams.sources)

    def _ip(self, name: str) -> cameras_mod.IpCamera:
        name = (name or "").strip().lower()
        for c in self.cams.ip.values():
            if not name or name in c.name.lower():
                return c
        raise cameras_mod.CameraError(f"нет IP-камеры «{name}»" if name else "IP-камер нет — добавьте в приложении")

    def _show(self, what: str, src_id: str, name: str, device: str, channel: str, **extra) -> None:
        event = {"type": "show", "what": what, "camera": src_id, "name": name,
                 "device": (device or "").strip().lower(), "channel": channel, **extra}
        self._last = (self._clock(), event)       # приложение подключится позже (ТВ только включили) — получит в hello
        self.publish(event)
        if self._started_tv:            # приложение на ТВ только запускается — повторяем, когда оно подключится
            import asyncio

            async def again():
                for delay in TV_REPEAT:
                    await asyncio.sleep(delay)
                    self.publish(event)
            task = asyncio.get_running_loop().create_task(again())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    _started_tv = False
    _last: tuple | None = None
    SHOW_MEMORY = 20.0

    def recent_show(self) -> dict | None:
        """Команда «покажи» за последние 20 с — для приложения, которое подключилось уже после неё."""
        if self._last and self._clock() - self._last[0] < self.SHOW_MEMORY:
            return self._last[1]
        return None

    async def _wake(self, device: str) -> None:
        self._started_tv = False
        if self.wake_tv is not None and TV_WORDS.search(device or ""):
            try:
                self._started_tv = bool(await self.wake_tv())
            except Exception as e:  # noqa: BLE001 — показ на других экранах это не должно ломать
                log.warning("камеры: не открыл Jarvis на телевизоре: %r", e)

    async def snapshot(self, cam: cameras_mod.IpCamera) -> Path:
        """Кадр основного потока в полном размере → recordings/<камера>/snapshots/ГГГГММДД-ЧЧММСС.jpg."""
        url = cam.url if cam.path not in ("/11", "/12") else cameras_mod.IpCamera(
            cam.id, cam.name, cam.host, cam.port, "/11", cam.user, cam.password).url
        jpg = await self._probe(url, width=1920)
        d = self.rec.root / cam.id / "snapshots"
        d.mkdir(parents=True, exist_ok=True)
        p = d / (time.strftime("%Y%m%d-%H%M%S", time.localtime(self._clock())) + ".jpg")
        p.write_bytes(jpg)
        return p

    async def call(self, args: dict, channel: str = "voice") -> str:
        action = str(args.get("action", "")).strip()
        device = str(args.get("device", "") or "")
        if action not in ACTIONS:
            raise cameras_mod.CameraError(f"не знаю «{action}»")
        if action in ("show", "sound_on", "sound_off", "hide", "recordings"):
            if action != "hide":
                await self._wake(device)
            if action == "recordings":
                cam = self._ip(str(args.get("camera", "")))
                self._show("recordings", cam.id, cam.name, device, channel)
                return f"Открываю записи камеры «{cam.name}»."
            src = self.cams.find(str(args.get("camera", "")))
            if action == "hide":
                self._show("hide", src.id, src.name, device, channel)
                return "Закрыл."
            self._show("camera", src.id, src.name, device, channel,
                       sound={"sound_on": True, "sound_off": False}.get(action))
            return {"show": f"Показываю «{src.name}».", "sound_on": f"Включаю звук камеры «{src.name}».",
                    "sound_off": "Выключил звук камеры."}[action]
        cam = self._ip(str(args.get("camera", "")))
        ctl = hichip.HiChip(cam.host, cam.user, cam.password)
        if action in MOVES:
            if self.rec:
                self.rec.mute(cam.id)                       # поворот — не «движение»
            await ctl.move(action)
            return f"Повернул камеру {MOVES[action]}."
        if action == "preset":
            n = int(args.get("number") or 1)
            if self.rec:
                self.rec.mute(cam.id)
            await ctl.preset("goto", n)
            return f"Камера на позиции {n}."
        if action in ("mic_on", "mic_off"):
            await ctl.set("audio", action == "mic_on")
            return "Микрофон камеры включён." if action == "mic_on" else "Микрофон камеры выключен."
        if action.startswith("night_"):
            mode = {"night_on": "open", "night_off": "close", "night_auto": "auto"}[action]
            await ctl.set("infrared", mode)
            return {"open": "Ночная подсветка включена.", "close": "Подсветка выключена.",
                    "auto": "Подсветка в автоматическом режиме."}[mode]
        if action == "snapshot":
            p = await self.snapshot(cam)
            with contextlib.suppress(Exception):
                self._show("snapshot", cam.id, cam.name, device, channel, file=p.name)
            return f"Снимок с камеры «{cam.name}» сохранён."
        raise cameras_mod.CameraError(f"не знаю «{action}»")
