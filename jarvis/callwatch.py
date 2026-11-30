"""Связка ПК ↔ умный дом.

1. Автопауза при звонке (`JARVIS_CALL_PAUSE=1`): когда на ПК начался созвон — микрофон занят программой
   звонков (Telegram, Zoom, Discord, браузер с Meet и т. п.) или включилась камера, — ставит на паузу то, что
   играет: плееры ПК (MPRIS и свою музыку), Яндекс Станцию и телевизор Android TV. После звонка возвращает
   воспроизведение только того, что сам поставил на паузу.
2. Датчики ПК в Home Assistant (`JARVIS_HASS_PC_SENSORS=1`): публикует через REST API Home Assistant
   (`POST /api/states/<entity_id>`) сущности `binary_sensor.jarvis_pc_in_call`, `binary_sensor.jarvis_pc_mic_busy`,
   `binary_sensor.jarvis_pc_camera_busy`, `sensor.jarvis_pc_cpu`, `sensor.jarvis_pc_ram` — по ним HA может строить
   свои автоматизации («за компьютером созвон — приглушить свет в коридоре»).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Iterable

import httpx

log = logging.getLogger("jarvis.callwatch")

INTERVAL = 10.0
# Программы, чей открытый микрофон означает звонок. Совпадение — по подстроке в имени программы.
DEFAULT_CALL_APPS = (
    "telegram", "zoom", "discord", "skype", "teams", "slack", "whatsapp", "viber", "meet",
    "chrome", "chromium", "firefox", "brave", "yandex", "opera", "vivaldi", "edge", "webex", "jitsi",
)
IGNORE_APPS = ("jarvis", "webkit", "speech-dispatcher")


def parse_apps(raw: str) -> tuple[str, ...]:
    items = tuple(x.strip().lower() for x in (raw or "").replace(";", ",").split(",") if x.strip())
    return items or DEFAULT_CALL_APPS


def in_call(telemetry: dict, call_apps: Iterable[str] = DEFAULT_CALL_APPS) -> tuple[bool, str]:
    """(идёт ли звонок, чем он определён) по телеметрии pc.PC.telemetry()."""
    apps = [str(a) for a in telemetry.get("mic_apps") or []]
    for app in apps:
        low = app.lower()
        if any(x in low for x in IGNORE_APPS):
            continue
        if any(x in low for x in call_apps):
            return True, app
    if telemetry.get("camera_busy"):
        return True, "камера"
    return False, ""


class CallWatch:
    def __init__(self, computer=None, tv=None, player=None, hass_url: str = "", hass_token: str = "",
                 station_entity: str = "", pause_fn: Callable[[], bool] = lambda: False,
                 sensors_fn: Callable[[], bool] = lambda: False, apps_fn: Callable[[], str] = lambda: "",
                 bus=None, store=None, client: httpx.AsyncClient | None = None, interval: float = INTERVAL,
                 clock=time.time):
        self.computer, self.tv, self.player = computer, tv, player
        self.url, self.token = hass_url.rstrip("/"), hass_token
        self.station_entity = station_entity.strip()
        self.pause_fn, self.sensors_fn, self.apps_fn = pause_fn, sensors_fn, apps_fn
        self.bus, self.store = bus, store
        self._client = client or httpx.AsyncClient(timeout=6.0)
        self.interval = interval
        self.clock = clock
        self.active = False
        self.reason = ""
        self.since = 0.0
        self.paused: dict[str, str] = {}  # что мы сами поставили на паузу: "pc" | "player" | "station" | "tv" → id
        self.last: dict = {}

    @property
    def hass(self) -> bool:
        return bool(self.url and self.token)

    def public(self) -> dict:
        return {
            "pause_enabled": bool(self.pause_fn()),
            "sensors_enabled": bool(self.sensors_fn()) and self.hass,
            "in_call": self.active,
            "reason": self.reason,
            "since": self.since,
            "paused": sorted(self.paused),
        }

    async def _hass(self, method: str, path: str, **kw):
        r = await self._client.request(method, self.url + path, headers={"Authorization": f"Bearer {self.token}"}, **kw)
        if r.status_code >= 400:
            raise httpx.HTTPStatusError(f"HA {r.status_code}", request=r.request, response=r)
        return r.json() if r.content else None

    # --- один такт ---------------------------------------------------------------------------
    async def tick(self) -> dict | None:
        if self.computer is None or not (self.pause_fn() or self.sensors_fn()):
            return None
        try:
            tele = await self.computer.telemetry()
        except Exception:
            log.exception("телеметрия ПК для сторожа звонков")
            return None
        self.last = tele
        busy, why = in_call(tele, parse_apps(self.apps_fn()))
        if busy and not self.active:
            self.active, self.reason, self.since = True, why, self.clock()
            if self.pause_fn():
                await self._pause_all()
            self._note(f"начался звонок ({why})" + (f", на паузе: {', '.join(sorted(self.paused))}" if self.paused else ""))
        elif not busy and self.active:
            self.active, self.reason = False, ""
            resumed = await self._resume_all()
            self._note("звонок закончился" + (f", продолжил: {', '.join(resumed)}" if resumed else ""))
        if self.sensors_fn() and self.hass:
            with contextlib.suppress(Exception):
                await self.publish(tele)
        return self.public()

    async def run(self) -> None:
        while True:
            with contextlib.suppress(Exception):
                await self.tick()
            await asyncio.sleep(self.interval)

    def _note(self, text: str) -> None:
        log.info("сторож звонков: %s", text)
        if self.bus is not None:
            with contextlib.suppress(Exception):
                self.bus.publish({"type": "call", **self.public(), "text": text})
        if self.store is not None:
            with contextlib.suppress(Exception):
                self.store.log("callwatch", "pc", "tool", "call_watch", {"text": text})

    # --- пауза и возврат ---------------------------------------------------------------------
    async def _pause_all(self) -> None:
        self.paused = {}
        if self.player is not None and getattr(self.player, "state", "") == "playing":
            with contextlib.suppress(Exception):
                self.player.control("pause", None)
                self.paused["player"] = "ffplay"
        if self.computer is not None:
            with contextlib.suppress(Exception):
                players = await self.computer.players()
                if any(p.get("status") == "Playing" for p in players):
                    await self.computer.media("pause")
                    self.paused["pc"] = "mpris"
        if self.hass:
            station = await self._station()
            if station:
                with contextlib.suppress(Exception):
                    st = await self._hass("GET", f"/api/states/{station}")
                    if (st or {}).get("state") == "playing":
                        await self._hass("POST", "/api/services/media_player/media_pause", json={"entity_id": station})
                        self.paused["station"] = station
        if self.tv is not None and getattr(self.tv, "enabled", False):
            with contextlib.suppress(Exception):
                st = await self.tv.find_entity()
                if st.get("state") == "on":
                    await self._hass("POST", "/api/services/remote/send_command",
                                     json={"entity_id": st["entity_id"], "command": "MEDIA_PAUSE"})
                    self.paused["tv"] = st["entity_id"]

    async def _resume_all(self) -> list[str]:
        done: list[str] = []
        paused, self.paused = self.paused, {}
        if "player" in paused and self.player is not None:
            with contextlib.suppress(Exception):
                self.player.control("play", None)
                done.append("музыка ПК")
        if "pc" in paused and self.computer is not None:
            with contextlib.suppress(Exception):
                await self.computer.media("play")
                done.append("плеер ПК")
        if "station" in paused:
            with contextlib.suppress(Exception):
                await self._hass("POST", "/api/services/media_player/media_play", json={"entity_id": paused["station"]})
                done.append("Станция")
        if "tv" in paused:
            with contextlib.suppress(Exception):
                await self._hass("POST", "/api/services/remote/send_command",
                                 json={"entity_id": paused["tv"], "command": "MEDIA_PLAY"})
                done.append("телевизор")
        return done

    async def _station(self) -> str:
        if self.station_entity:
            return self.station_entity
        with contextlib.suppress(Exception):
            states = await self._hass("GET", "/api/states") or []
            self.station_entity = next((s["entity_id"] for s in states
                                        if str(s.get("entity_id", "")).startswith("media_player.yandex_station")), "")
        return self.station_entity

    # --- датчики в Home Assistant ----------------------------------------------------------
    def sensor_states(self, tele: dict) -> list[tuple[str, str, dict]]:
        busy, why = in_call(tele, parse_apps(self.apps_fn()))
        on = lambda v: "on" if v else "off"  # noqa: E731
        return [
            ("binary_sensor.jarvis_pc_in_call", on(busy),
             {"friendly_name": "ПК: идёт звонок", "device_class": "occupancy", "source": why}),
            ("binary_sensor.jarvis_pc_mic_busy", on(tele.get("mic_busy")),
             {"friendly_name": "ПК: микрофон занят", "apps": list(tele.get("mic_apps") or [])}),
            ("binary_sensor.jarvis_pc_camera_busy", on(tele.get("camera_busy")),
             {"friendly_name": "ПК: камера включена"}),
            ("sensor.jarvis_pc_cpu", str(tele.get("cpu_pct", 0)),
             {"friendly_name": "ПК: загрузка CPU", "unit_of_measurement": "%", "state_class": "measurement"}),
            ("sensor.jarvis_pc_ram", str(tele.get("ram_pct", 0)),
             {"friendly_name": "ПК: занято ОЗУ", "unit_of_measurement": "%", "state_class": "measurement"}),
        ]

    async def publish(self, tele: dict) -> int:
        sent = 0
        for entity_id, state, attrs in self.sensor_states(tele):
            await self._hass("POST", f"/api/states/{entity_id}", json={"state": state, "attributes": attrs})
            sent += 1
        return sent
