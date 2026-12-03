"""Куда ещё звучит музыка Jarvis, кроме компьютера: телевизор, само устройство (телефон, планшет) и
Яндекс Станция — по одному, по нескольку или все сразу. Очередь, «Моя волна» и кнопки — общие.

Телевизор: трек в VLC по ADB. Устройство: приложение получает событие и играет поток у себя (<audio>).
Ссылку на поток оба получают не от Яндекса, а через ядро (/music/tv/<ключ>): не важно, к какому
адресу привязана ссылка Яндекса, и ключ живёт недолго. Станция играет трек Яндекс Музыки сама, по его
номеру (Home Assistant, интеграция YandexStation). Ход трека считает проигрыватель: длина трека —
следующий, как с ffplay на компьютере.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time

log = logging.getLogger("jarvis.music_tv")

VLC = "org.videolan.vlc"
KEY_TTL = 6 * 3600
STOP_DELAY = 1.5        # остановили трек и за столько не включили новый — гасим VLC
OUTPUTS = ("pc", "tv", "both")


async def tailnet_url() -> str:
    """Адрес ядра для телевизора: имя этого ПК в Tailscale (Tailscale Serve отдаёт ядро по HTTPS)."""
    try:
        proc = await asyncio.create_subprocess_exec("tailscale", "status", "--json", stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 5)
        name = (json.loads(out).get("Self") or {}).get("DNSName", "").rstrip(".")
        return f"https://{name}" if name else ""
    except (OSError, ValueError, TimeoutError):
        return ""


class TimedProc:
    """Как процесс ffplay для проигрывателя: «играет», пока не пройдёт длина трека или не остановят."""

    def __init__(self, seconds: float, on_kill):
        self.returncode: int | None = None
        self._done = asyncio.Event()
        self._seconds, self._on_kill = max(1.0, seconds), on_kill

    async def wait(self) -> int:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._done.wait(), self._seconds)
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        if self.returncode is None:
            self.returncode = -9
            self._done.set()
            self._on_kill()


class MultiProc:
    """Несколько выходов сразу: ход трека — по главному (компьютер, если он среди выходов), стоп — всех."""

    def __init__(self, main, *others):
        self.main, self.others = main, others

    @property
    def returncode(self):
        return self.main.returncode

    async def wait(self) -> int:
        code = await self.main.wait()
        for o in self.others:
            o.kill()
        return code

    def kill(self) -> None:
        for o in self.others:
            o.kill()
        self.main.kill()


def BothProc(pc, tv) -> MultiProc:       # noqa: N802 — прежнее имя: компьютер и телевизор
    return MultiProc(pc, tv)


class Streams:
    """Ключи на потоки: /music/tv/<ключ> отдаёт поток трека телевизору и устройствам."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.links: dict[str, tuple[str, float]] = {}     # ключ → (ссылка на поток, до какого времени)

    def add(self, url: str) -> str:
        now = self._clock()
        self.links = {k: v for k, v in self.links.items() if v[1] > now}
        key = secrets.token_urlsafe(16)
        self.links[key] = (url, now + KEY_TTL)
        return key

    def link(self, key: str) -> str | None:
        hit = self.links.get(key)
        return hit[0] if hit and hit[1] > self._clock() else None


class _Later:
    """Остановили трек и за STOP_DELAY не включили новый — значит, пауза или стоп: гасим выход."""

    def __init__(self):
        self._gen = 0

    def next(self) -> int:
        self._gen += 1
        return self._gen

    def stop_later(self, gen: int, stop) -> None:
        async def run():
            await asyncio.sleep(STOP_DELAY)
            if gen == self._gen:
                with contextlib.suppress(Exception):
                    await stop()
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(run())


class DeviceOut:
    """Звук на самом устройстве (телефон, планшет): приложение ловит событие music_out и играет поток."""

    def __init__(self, device: str, name: str, publish, streams: Streams):
        self.device, self.name, self.publish, self.streams = device, name, publish, streams
        self._later = _Later()

    async def start(self, url: str, offset: float, duration: float, track=None) -> TimedProc:
        key = self.streams.add(url)
        gen = self._later.next()
        self.publish({"type": "music_out", "device": self.device, "action": "play", "key": key,
                      "offset": round(max(0.0, offset), 1),
                      "title": getattr(track, "label", "") if track is not None else ""})
        return TimedProc((duration - offset) if duration else 600.0,
                         lambda: self._later.stop_later(gen, self._stop))

    async def _stop(self) -> None:
        self.publish({"type": "music_out", "device": self.device, "action": "stop"})


class StationOut:
    """Яндекс Станция играет трек Яндекс Музыки сама — по номеру трека; перемотки нет, начинает сначала."""

    def __init__(self, station):
        self.station = station
        self._later = _Later()

    async def start(self, url: str, offset: float, duration: float, track=None) -> TimedProc:
        if track is None or getattr(track, "source", "") != "yandex":
            raise OSError("Станция играет только треки Яндекс Музыки")
        gen = self._later.next()
        await self.station._request("POST", "/api/services/media_player/play_media", json={
            "entity_id": await self.station.find(), "media_content_id": str(track.ref).split(":")[0],
            "media_content_type": "track"})
        return TimedProc((duration - offset) if duration else 600.0,
                         lambda: self._later.stop_later(gen, self._stop))

    async def _stop(self) -> None:
        await self.station.control("pause")


class TvOut:
    def __init__(self, adb, base_url=tailnet_url, clock=time.monotonic, streams: Streams | None = None):
        self.adb, self._base_url, self._clock = adb, base_url, clock
        self.streams = streams or Streams(clock)
        self._base = ""
        self._gen = 0

    @property
    def links(self) -> dict:
        return self.streams.links

    def link(self, key: str) -> str | None:
        return self.streams.link(key)

    async def start(self, url: str, offset: float, duration: float, track=None) -> TimedProc:
        if not self._base:
            self._base = await self._base_url()
        if not self._base:
            raise OSError("не знаю адрес ядра для телевизора (Tailscale не отвечает)")
        key = self.streams.add(url)
        self._gen += 1
        args = ["am", "start", "-a", "android.intent.action.VIEW", "-d", f"{self._base}/music/tv/{key}",
                "-t", "audio/mpeg", "-p", VLC, "--ez", "from_start", "false"]
        if offset > 1:
            args += ["--el", "position", str(int(offset * 1000))]
        await self.adb.shell(*args)
        gen = self._gen
        return TimedProc((duration - offset) if duration else 600.0, lambda: self._stop_later(gen))

    def _stop_later(self, gen: int) -> None:
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self._stop_if_idle(gen))

    async def _stop_if_idle(self, gen: int) -> None:
        await asyncio.sleep(STOP_DELAY)
        if gen == self._gen:               # следующий трек не включился — пауза или стоп
            with contextlib.suppress(Exception):
                await self.adb.shell("am", "force-stop", VLC)
