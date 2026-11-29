"""Правила-сторожа умного дома и разбор внешних MCP-серверов из настроек.

1. Датчики аварии (`moisture` — протечка, `smoke` — дым, `gas` — газ, `carbon_monoxide` — угарный газ):
   при переходе в `on` мгновенно шлют тревогу (`priority=5`), полосу в интерфейс и срочное голосовое
   оповещение даже ночью.
2. Долго открытые двери/окна/ворота (`JARVIS_DOOR_ALERT_MIN`, по умолчанию 15 мин; 0 — выключено):
   если датчик `door` / `window` / `garage_door` открыт дольше порога, отправляют напоминание владельцу.
"""
from __future__ import annotations

import contextlib
import re
import time
from collections.abc import Iterable
from urllib.parse import urlsplit

HAZARD_KINDS = {
    "moisture": "Протечка воды",
    "smoke": "Обнаружен дым",
    "gas": "Утечка газа",
    "carbon_monoxide": "Угарный газ",
}
OPEN_KINDS = frozenset({"door", "window", "garage_door"})
RESERVED_MCP = frozenset({"jarvis", "github", "home"})
MCP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,24}$")


def parse_extra_mcp(entries: Iterable[str]) -> list[dict]:
    """Строки вида `name=https://host/mcp` или `name=https://host/mcp|confirm` → список серверов MCP."""
    out: list[dict] = []
    seen: set[str] = set()
    for raw in entries:
        line = str(raw).strip()
        if not line or "=" not in line:
            continue
        name, rest = line.split("=", 1)
        name = name.strip().lower()
        if not MCP_NAME_RE.match(name) or name in RESERVED_MCP or name in seen:
            continue
        confirm_req = False
        if "|" in rest:
            url_part, flags = rest.split("|", 1)
            confirm_req = "confirm" in {f.strip().lower() for f in flags.split(",")}
        else:
            url_part = rest
        url = url_part.strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            continue
        seen.add(name)
        out.append({"name": name, "url": url, "confirm": confirm_req})
    return out


class HomeRules:
    def __init__(self, store, bus, notifier=None, announce=None, door_min_fn=lambda: 15.0, clock=time.time):
        self.store = store
        self.bus = bus
        self.notifier = notifier
        self.announce = announce  # async fn(text, urgent=False) -> bool
        self.door_min_fn = door_min_fn
        self.clock = clock
        self._active_hazards: set[str] = set()
        self._opened_since: dict[str, tuple[float, str]] = {}  # entity_id → (ts, label)
        self._alerted_open: set[str] = set()

    def _label(self, item: dict) -> str:
        name = item.get("name") or item.get("entity_id") or "датчик"
        area = item.get("area") or ""
        return f"{name} ({area})" if area else str(name)

    async def inspect_item(self, item: dict) -> str | None:
        """Проверить обновлённое состояние одного датчика. Возвращает текст сработавшей тревоги или None."""
        if not isinstance(item, dict) or not item.get("available", True):
            return None
        eid = str(item.get("entity_id") or "")
        kind = str(item.get("kind") or "")
        val = str(item.get("state") or "").lower()
        is_on = val in ("on", "open", "detected", "true")

        if kind in HAZARD_KINDS:
            if is_on and eid not in self._active_hazards:
                self._active_hazards.add(eid)
                msg = f"{HAZARD_KINDS[kind]}: {self._label(item)}!"
                await self._fire(eid, kind, msg, urgent=True)
                return msg
            if not is_on:
                self._active_hazards.discard(eid)
            return None

        if kind in OPEN_KINDS:
            if is_on:
                if eid not in self._opened_since:
                    self._opened_since[eid] = (self.clock(), self._label(item))
            else:
                self._opened_since.pop(eid, None)
                self._alerted_open.discard(eid)
        return None

    async def tick(self) -> list[str]:
        """Проверить датчики дверей и окон, открытые дольше порога JARVIS_DOOR_ALERT_MIN."""
        limit_min = float(self.door_min_fn() or 0)
        if limit_min <= 0 or not self._opened_since:
            return []
        now = self.clock()
        threshold = limit_min * 60.0
        fired: list[str] = []
        for eid, (since, label) in list(self._opened_since.items()):
            if eid in self._alerted_open or now - since < threshold:
                continue
            self._alerted_open.add(eid)
            mins = max(1, round((now - since) / 60.0))
            msg = f"Открыто уже {mins} мин: {label}."
            await self._fire(eid, "open_too_long", msg, urgent=False)
            fired.append(msg)
        return fired

    async def _fire(self, entity_id: str, rule: str, message: str, *, urgent: bool) -> None:
        prio = 5 if urgent else 4
        self.store.log("rules", "home", "alert", f"rule:{rule}",
                       {"entity_id": entity_id, "message": message, "priority": prio})
        self.bus.publish({"type": "health", "text": ("🚨 " if urgent else "🚪 ") + message})
        if self.notifier is not None and self.notifier.available:
            with contextlib.suppress(Exception):
                await self.notifier.send(message, title="Сторож дома", priority=prio, private=not urgent)
        if self.announce is not None:
            with contextlib.suppress(Exception):
                await self.announce(message, urgent=urgent)
