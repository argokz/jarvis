"""Home Assistant для быстрого голосового контура: инструменты Assist по MCP (JSON-RPC поверх HTTP).

Адрес тот же, что у агента (HASS_MCP_PATH, по умолчанию /api/mcp/assist): видны только сущности,
открытые голосовым ассистентам. Модель выбирает инструмент — здесь вызов только пересылается в HA.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable

import httpx

log = logging.getLogger("jarvis.home")

# Не нужны роутеру: время уже есть в реплике, таймеров и колонок-спутников HA нет.
SKIP = frozenset({"llm__GetDateTime", "assist_satellite__HassBroadcast", "intent__HassCancelAllTimers"})
# Только читают состояние: после них модель должна ответить по результату.
READ_ONLY = frozenset({"homeassistant__GetLiveContext", "todo__get_items"})
# Домены и инструменты, которые всегда требуют подтверждения владельца
CRITICAL_DOMAINS = frozenset({"lock", "alarm_control_panel"})


def needs_confirm(tool: str, targets: Iterable[str], rules: Iterable[str] = (), *, domain: str = "") -> bool:
    """Нужно ли спросить подтверждение владельца перед действием в умном доме."""
    if tool in READ_ONLY or tool.endswith("__GetLiveContext") or tool.endswith("__get_items"):
        return False
    low_tool = tool.casefold()
    if domain.casefold() in CRITICAL_DOMAINS or "unlock" in low_tool or "disarm" in low_tool:
        return True
    norm_targets = [" ".join(str(t).split()).casefold() for t in targets if t]
    for raw in rules:
        rule = " ".join(str(raw).split()).casefold()
        if not rule:
            continue
        if "." in rule:
            if any(t == rule for t in norm_targets):
                return True
        elif any(rule in t for t in norm_targets):
            return True
    return False
TTL = 300.0       # список устройств и инструментов меняется редко
RETRY = 30.0      # HA недоступен — не проверять на каждой реплике
LIST_TIMEOUT = 2.0
STALE_MAX = 3600.0  # HA не отвечает — прежний список устройств годен ещё час
CALL_TIMEOUT = 10.0  # облачные устройства отвечают не сразу


class HomeError(Exception):
    pass


class Home:
    def __init__(self, url: str, token: str, path: str = "/api/mcp/assist",
                 client: httpx.AsyncClient | None = None, clock=time.monotonic):
        self.url, self.token = url.rstrip("/") + path, token
        self.enabled = bool(url and token)
        self._client = client or httpx.AsyncClient()
        self._clock = clock
        self._cache: tuple[float, tuple[list[dict], str] | None] | None = None
        self._good: tuple[float, tuple[list[dict], str]] | None = None  # последний полученный список и когда
        self._refresh: asyncio.Task | None = None
        self._id = 0
        # Владелец поменял дом (имя, комнату, имена для голоса): прежний список уже неверен — следующая реплика
        # ждёт новый, а загрузка, начатая до изменения, не должна записать старое поверх.
        self._dirty = False
        self._gen = 0
        self.confirm = None  # async fn(tool, args) -> bool
        self.confirm_rules = lambda: ()

    def invalidate(self) -> None:
        """Сбросить список устройств: «Клод, включи торшер» сразу после нового имени «торшер» должно сработать."""
        self._gen += 1
        self._dirty = True
        self._cache = None

    async def _rpc(self, method: str, params: dict | None = None, timeout: float = LIST_TIMEOUT) -> dict:
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": method, **({"params": params} if params else {})}
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json, text/event-stream"}
        try:
            r = await self._client.post(self.url, json=body, headers=headers, timeout=timeout)
        except httpx.TimeoutException as e:
            raise HomeError("Home Assistant не ответил вовремя; неизвестно, дошла ли команда") from e
        except httpx.HTTPError as e:
            raise HomeError(f"Home Assistant недоступен: {e}") from e
        if r.status_code != 200:
            raise HomeError(f"Home Assistant вернул {r.status_code}")
        try:
            data = r.json()
        except ValueError as e:
            raise HomeError("Home Assistant вернул не JSON") from e
        if "error" in data:
            raise HomeError(str(data["error"].get("message", data["error"])))
        return data.get("result") or {}

    async def context(self) -> tuple[list[dict], str] | None:
        """Инструменты в формате Anthropic и обзор устройств. None, если HA выключен или недоступен."""
        if not self.enabled:
            return None
        now = self._clock()
        if self._cache and now < self._cache[0]:
            return self._cache[1]
        good = None if self._dirty else self._fresh_good(now)
        if good is not None:
            # Список устарел, но есть прежний: реплика его и берёт, а новый подтягивается в фоне —
            # иначе каждые пять минут фраза ждала бы ответа HA.
            if self._refresh is None or self._refresh.done():
                self._refresh = asyncio.get_running_loop().create_task(self._load())
            return good
        return await self._load()

    def _fresh_good(self, now: float) -> tuple[list[dict], str] | None:
        return self._good[1] if self._good and now - self._good[0] < STALE_MAX else None

    async def _load(self) -> tuple[list[dict], str] | None:
        now, gen = self._clock(), self._gen
        try:
            listed = (await self._rpc("tools/list")).get("tools", [])
            tools = [{"name": t["name"], "description": t.get("description", ""), "input_schema": t["inputSchema"]}
                     for t in listed if t["name"] not in SKIP]
            prompts = (await self._rpc("prompts/list")).get("prompts", [])
            overview = ""
            if prompts:
                got = await self._rpc("prompts/get", {"name": prompts[0]["name"]})
                overview = "\n".join(m["content"].get("text", "") for m in got.get("messages", []))
                # HA дописывает «This device is not able to start timers»: это про его собственные таймеры,
                # а модель после такой строки отказывается ставить и наши (schedule_set).
                overview = "\n".join(line for line in overview.splitlines() if "timer" not in line.lower())
            value = (tools, overview) if tools else None
        except (HomeError, KeyError, TypeError, AttributeError) as e:
            log.warning("умный дом для роутера недоступен: %r", e)
            value = None
        if gen != self._gen:  # пока грузили, дом поменяли: этот список уже старый, не запоминаем его
            return value or self._fresh_good(now)
        if value:
            self._dirty = False
            self._good = (now, value)
            self._cache = (now + TTL, value)
            return value
        # сбой — не убираем дом из реплик: прежний список ещё годен, а вызов, если HA лежит, сам скажет об ошибке
        value = self._fresh_good(now)
        self._cache = (now + RETRY, value)
        return value

    async def call(self, name: str, args: dict) -> tuple[str, bool]:
        """Вызвать инструмент HA. Возвращает (текст результата, ошибка ли)."""
        if self.confirm is not None:
            targets = [str(args[k]) for k in ("name", "entity_id", "area") if args.get(k)]
            doms = args.get("domain") or []
            dom_list = [str(d) for d in (doms if isinstance(doms, list) else [doms])]
            rules = tuple(self.confirm_rules())
            if needs_confirm(name, targets, rules) or any(needs_confirm(name, targets, rules, domain=d) for d in dom_list):
                if not await self.confirm(name, args):
                    return "Действие требует подтверждения владельца и было отклонено.", True
        try:
            res = await self._rpc("tools/call", {"name": name, "arguments": args}, timeout=CALL_TIMEOUT)
        except HomeError as e:  # модель должна сказать об этом, а не «готово»
            return str(e), True
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        return text, bool(res.get("isError"))
