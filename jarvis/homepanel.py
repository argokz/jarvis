"""Умный дом для вкладки «Дом» в приложении: устройства по комнатам, команды, новые устройства.

Это пульт владельца, а не инструмент модели: приложение ходит сюда со своим токеном, а агент и быстрая
модель по-прежнему видят только то, что открыто голосовым ассистентам (см. home.py). Список комнат,
устройств и того, что открыто ассистенту, Home Assistant отдаёт только по WebSocket; команды — по REST.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from urllib.parse import urlsplit

import httpx
import websockets

from . import tv

log = logging.getLogger("jarvis.homepanel")
TIMEOUT = 10.0   # облачные устройства отвечают не сразу
ASSISTANT = "conversation"   # так Home Assistant называет встроенный Assist; его же видит MCP-сервер
# Изменился состав дома (новое устройство, переименование, другая комната) — клиент перечитывает снимок.
# Колонки, которые произносят текст через media_player.play_media с типом «text» (так делает YandexStation)
SPEAKERS = frozenset({"yandex_station"})
REGISTRY_EVENTS = ("entity_registry_updated", "device_registry_updated", "area_registry_updated")
RELOAD_PAUSE = 1.5   # перезагрузка службы шлёт десятки таких событий подряд — ждём, пока стихнет

# Чем можно управлять с вкладки. Замков и сигнализаций здесь нет: им нужно подтверждение, а не кнопка.
CONTROLS = frozenset({"light", "switch", "fan", "cover", "climate", "media_player", "remote", "vacuum", "humidifier",
                      "scene", "script", "button", "input_boolean"})
# Что стоит показывать из датчиков: остальное (сила сигнала, версии прошивки) — шум.
SENSORS = frozenset({"temperature", "humidity", "battery", "power", "energy", "door", "window", "motion",
                     "moisture", "smoke", "gas", "occupancy", "illuminance", "pm25", "carbon_dioxide"})
ON_STATES = frozenset({"on", "open", "opening", "playing", "paused", "idle", "cleaning", "heat", "cool",
                       "heat_cool", "auto", "dry", "fan_only", "buffering"})
# действие → (служба, из чего собрать данные вызова); домен берётся из сущности
ACTIONS = {
    "on": {"cover": "open_cover", "vacuum": "start", "button": "press", "*": "turn_on"},
    "off": {"cover": "close_cover", "vacuum": "return_to_base", "*": "turn_off"},
    "toggle": {"*": "toggle"},
    "brightness": {"light": "turn_on"},
    "volume": {"media_player": "volume_set"},
    "temperature": {"climate": "set_temperature"},
    "position": {"cover": "set_cover_position"},
    "play_pause": {"media_player": "media_play_pause"},
}
NO_TOGGLE = frozenset({"scene", "script", "button", "climate", "vacuum"})  # у них нет «переключить»


class PanelError(Exception):
    pass


def number(value, low: float, high: float, what: str) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise PanelError(f"{what}: нужно число") from None
    if not low <= n <= high:
        raise PanelError(f"{what}: от {low:g} до {high:g}")
    return n


def clean(value, limit: int, what: str) -> str:
    """Строка от владельца для реестра Home Assistant: без управляющих знаков, с пределом длины."""
    if not isinstance(value, str):
        raise PanelError(f"{what}: нужна строка")
    text = " ".join(value.split())
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise PanelError(f"{what}: только буквы, цифры и знаки препинания")
    if len(text) > limit:
        raise PanelError(f"{what}: не длиннее {limit} знаков")
    return text


def same(text: str) -> str:
    """Как Home Assistant сравнивает имена для голоса: без учёта регистра и лишних пробелов."""
    return " ".join(text.split()).casefold()


def service_call(entity_id: str, action: str, value=None) -> tuple[str, str, dict]:
    """Что вызвать в Home Assistant: (домен, служба, данные). Чужие домены и действия не пропускаются."""
    domain, _, name = entity_id.partition(".")
    if domain not in CONTROLS or not name or not all(c.isalnum() or c == "_" for c in name):
        raise PanelError(f"этим с вкладки управлять нельзя: {entity_id}")
    by_domain = ACTIONS.get(action)
    if by_domain is None:
        raise PanelError(f"неизвестное действие: {action}")
    service = by_domain.get(domain) or by_domain.get("*")
    if service is None or (action == "toggle" and domain in NO_TOGGLE) or (action == "off" and domain in ("scene", "button")):
        raise PanelError(f"«{action}» не подходит для {domain}")
    data: dict = {"entity_id": entity_id}
    if action == "brightness":
        data["brightness_pct"] = round(number(value, 1, 100, "яркость"))
    elif action == "volume":
        data["volume_level"] = round(number(value, 0, 100, "громкость") / 100, 2)
    elif action == "temperature":
        data["temperature"] = number(value, 5, 35, "температура")
    elif action == "position":
        data["position"] = round(number(value, 0, 100, "положение"))
    return domain, service, data


def item(state: dict, entry: dict, device: dict, area: str, exposed: bool) -> dict | None:
    """Строка вкладки из состояния сущности и записей реестров. None — показывать нечего."""
    entity_id = state["entity_id"]
    domain = entity_id.split(".")[0]
    attrs = state.get("attributes") or {}
    kind = attrs.get("device_class") or ""
    control = domain in CONTROLS
    if not control and not (domain in ("sensor", "binary_sensor") and kind in SENSORS):
        return None
    if entry.get("hidden_by") or entry.get("disabled_by"):
        return None
    # Пустые ИК-пульты Яндекса (supported_features == 0) уже разложены на отдельные button.* — не дублируем
    if domain == "remote" and int(attrs.get("supported_features") or 0) == 0:
        return None
    value = state.get("state")
    press = domain in ("button", "scene", "script")  # у них состояние — время последнего нажатия или «unknown»
    available = value not in (("unavailable", None) if press else ("unavailable", "unknown", None))
    out = {
        "entity_id": entity_id, "domain": domain, "kind": kind,
        # название от владельца HA и так кладёт в friendly_name, но состояние перепишет чуть позже, чем реестр
        "name": entry.get("name") or attrs.get("friendly_name") or entry.get("original_name") or entity_id,
        "device": device.get("name_by_user") or device.get("name") or "",
        "area": area, "control": control, "available": available, "exposed": exposed,
        # настройки и диагностика устройства (десяток тумблеров аэрогриля) — под отдельной галочкой
        "secondary": bool(entry.get("entity_category")),
        "state": ("" if press else value) if available else "недоступно",
        "on": (value in ON_STATES) if control and available and not press else None,
        "entry_id": entry.get("config_entry_id") or "",
        "area_id": entry.get("area_id") or device.get("area_id") or "",
        # как ещё называть устройство голосом; None в списке HA — место самого названия, это не имя
        "aliases": sorted(str(a) for a in entry.get("aliases") or [] if a),
        "renamed": bool(entry.get("name")),  # имя задано владельцем, а не производителем
        "speaks": domain == "media_player" and entry.get("platform") in SPEAKERS,  # умеет произнести текст
        "unit": attrs.get("unit_of_measurement") or "",
    }
    if domain == "light" and attrs.get("brightness") is not None:
        out["brightness"] = max(1, round(attrs["brightness"] / 255 * 100))
    if domain == "light":
        out["dimmable"] = any(m != "onoff" for m in attrs.get("supported_color_modes") or [])
    if domain == "media_player" and attrs.get("volume_level") is not None:
        out["volume"] = round(attrs["volume_level"] * 100)
    if domain == "climate":
        out["temperature"], out["current"] = attrs.get("temperature"), attrs.get("current_temperature")
    if domain == "cover" and attrs.get("current_position") is not None:
        out["position"] = attrs["current_position"]
    if domain == "remote":
        out["tv"] = True
        act = tv.app_title(str(attrs.get("current_activity") or ""))
        if act:
            out["activity"] = act
    return out


class Panel:
    def __init__(self, url: str, token: str, client: httpx.AsyncClient | None = None, connect=websockets.connect):
        self.url, self.token = url.rstrip("/"), token
        self.enabled = bool(url and token)
        self._client = client or httpx.AsyncClient(timeout=TIMEOUT)
        self._connect = connect
        self.changed = lambda: None  # ядро подставит сброс кэша у home.Home: голос должен сразу увидеть новое
        self.state_hooks: list = []  # fn(entity_id, new_state) — любое изменение (датчики присутствия для камер)
        # что показываем на вкладке: сущность → (запись реестра, устройство, комната, открыта ли ассистенту);
        # по нему событие об изменении состояния превращается в строку вкладки без нового опроса реестров
        self._index: dict[str, tuple[dict, dict, str, bool]] = {}
        self._items: dict[str, dict] = {}
        self._undo_stack: list[dict] = []
        self.live_ok = False  # подписка на изменения сейчас установлена
        self._inflight: asyncio.Task | None = None  # общий запрос снимка, если несколько окон спросили сразу

    def _socket(self):
        if not self.enabled:
            raise PanelError("Home Assistant не подключён: задайте HASS_URL и HASS_TOKEN")
        parts = urlsplit(self.url)
        address = f"{'wss' if parts.scheme == 'https' else 'ws'}://{parts.netloc}/api/websocket"
        return self._connect(address, open_timeout=TIMEOUT, max_size=16 * 2**20)

    async def _login(self, ws) -> None:
        await ws.recv()  # auth_required
        await ws.send(json.dumps({"type": "auth", "access_token": self.token}))
        if json.loads(await ws.recv()).get("type") != "auth_ok":
            raise PanelError("Home Assistant не принял токен")

    async def _ws(self, *commands: dict) -> list:
        """Одно соединение: вход по токену, команды пачкой без ожидания по одной, ответы в том же порядке."""
        if not commands:
            return []
        try:
            async with self._socket() as ws:
                await self._login(ws)
                for i, command in enumerate(commands, 1):
                    await ws.send(json.dumps({"id": i, **command}))
                results: dict[int, object] = {}
                while len(results) < len(commands):
                    reply = json.loads(await ws.recv())
                    rid = reply.get("id")
                    if reply.get("type") == "result" and isinstance(rid, int) and 1 <= rid <= len(commands):
                        if not reply.get("success"):
                            raise PanelError((reply.get("error") or {}).get("message") or "Home Assistant отказал")
                        results[rid] = reply.get("result")
                return [results[i] for i in range(1, len(commands) + 1)]
        except (OSError, TimeoutError, websockets.WebSocketException, ValueError) as e:
            raise PanelError(f"Home Assistant недоступен: {e}") from e

    async def _rest(self, method: str, path: str, **kw):
        try:
            r = await self._client.request(method, self.url + path, headers={"Authorization": f"Bearer {self.token}"}, **kw)
        except httpx.HTTPError as e:
            raise PanelError(f"Home Assistant недоступен: {e}") from e
        if r.status_code >= 400:
            raise PanelError(f"Home Assistant ответил {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else None

    async def overview(self) -> dict:
        """Устройства по комнатам, подключённые службы производителей и то, что найдено, но не добавлено."""
        if self._inflight is None or self._inflight.done():
            self._inflight = asyncio.get_running_loop().create_task(self._fetch_overview())
        try:
            return await asyncio.shield(self._inflight)
        finally:
            if self._inflight and self._inflight.done():
                self._inflight = None

    async def _fetch_overview(self) -> dict:
        areas, devices, entities, exposed, flows = await self._ws(
            {"type": "config/area_registry/list"}, {"type": "config/device_registry/list"},
            {"type": "config/entity_registry/list"}, {"type": "homeassistant/expose_entity/list"},
            {"type": "config_entries/flow/progress"})
        states, entries = await asyncio.gather(
            self._rest("GET", "/api/states"),
            self._rest("GET", "/api/config/config_entries/entry"),
        )
        area_name = {a["area_id"]: a["name"] for a in areas}
        device_by = {d["id"]: d for d in devices}
        entry_by = {e["entity_id"]: e for e in entities}
        shown = (exposed or {}).get("exposed_entities") or {}
        items, index = [], {}
        for state in states:
            entry = entry_by.get(state["entity_id"], {})
            device = device_by.get(entry.get("device_id"), {})
            area = area_name.get(entry.get("area_id") or device.get("area_id"), "")
            known = (entry, device, area, bool((shown.get(state["entity_id"]) or {}).get(ASSISTANT)))
            made = item(state, *known)
            if made:
                items.append(made)
                index[state["entity_id"]] = known
        self._index = index
        self._items = {i["entity_id"]: i for i in items}
        items.sort(key=lambda i: (i["area"] == "", i["area"], not i["control"], i["secondary"], i["name"].lower()))
        used: dict[str, int] = {}  # служба производителя → сколько её строк на вкладке
        for i in items:
            if i["entry_id"]:
                used[i["entry_id"]] = used.get(i["entry_id"], 0) + 1
        found: dict[tuple, dict] = {}  # роутер объявляет себя по UPnP много раз — показываем один
        for f in flows or []:
            context = f.get("context") or {}
            if context.get("source") in ("user", "reauth", "reconfigure"):
                continue
            title = (context.get("title_placeholders") or {}).get("name") or f.get("handler", "")
            found.setdefault((f.get("handler"), title), {"flow_id": f["flow_id"], "handler": f.get("handler", ""), "title": title})
        return {
            "url": self.url,
            "areas": sorted({i["area"] for i in items if i["area"]}),
            "rooms": sorted(({"id": a["area_id"], "name": a["name"]} for a in areas), key=lambda r: r["name"].lower()),
            "items": items,
            # службы производителей, через которые приходят устройства: их можно опросить заново
            "integrations": [{"entry_id": e["entry_id"], "domain": e["domain"], "title": e.get("title") or e["domain"],
                              "state": e.get("state", ""), "devices": used[e["entry_id"]]}
                             for e in entries if e["entry_id"] in used],
            "discovered": list(found.values()),
        }

    async def act(self, entity_id: str, action: str, value=None) -> dict:
        domain, service, data = service_call(entity_id, action, value)
        prev = self._items.get(entity_id)
        rev = self._reverse_step(entity_id, domain, action, prev)
        await self._rest("POST", f"/api/services/{domain}/{service}", json=data)
        if rev is not None:
            self._undo_stack.append(rev)
            if len(self._undo_stack) > 10:
                self._undo_stack.pop(0)
        return {"ok": True, "service": f"{domain}.{service}"}

    @staticmethod
    def _reverse_step(entity_id: str, domain: str, action: str, prev: dict | None) -> dict | None:
        if domain in ("scene", "script", "button"):
            return None
        name = (prev or {}).get("name") or entity_id
        if action == "toggle" and domain not in NO_TOGGLE:
            if prev is not None and prev.get("on") is not None:
                return {"entity_id": entity_id, "name": name, "action": "on" if prev["on"] else "off", "value": None}
            return {"entity_id": entity_id, "name": name, "action": "toggle", "value": None}
        if action in ("on", "off") and prev is not None and prev.get("on") is not None:
            return {"entity_id": entity_id, "name": name, "action": "on" if prev["on"] else "off", "value": None}
        if action in ("brightness", "volume", "temperature", "position") and prev is not None:
            if prev.get(action) is not None:
                return {"entity_id": entity_id, "name": name, "action": action, "value": prev[action]}
            if action == "brightness" and prev.get("on") is False:
                return {"entity_id": entity_id, "name": name, "action": "off", "value": None}
        return None

    async def undo(self) -> dict:
        """Отменить последнюю команду вкладки «Дом», вернув прежнее состояние устройства."""
        if not self._undo_stack:
            raise PanelError("нет недавней команды, которую можно отменить")
        step = self._undo_stack.pop()
        domain, service, data = service_call(step["entity_id"], step["action"], step["value"])
        await self._rest("POST", f"/api/services/{domain}/{service}", json=data)
        return {"ok": True, "entity_id": step["entity_id"], "name": step["name"], "action": step["action"]}

    async def broadcast_say(self, text: str) -> dict:
        """Произнести объявление сразу на всех говорящих колонках дома."""
        phrase = clean(text, 300, "фраза")
        if not phrase:
            raise PanelError("нечего говорить")
        if not self._items and self.enabled:
            await self.overview()
        speakers = [i for i in self._items.values() if i.get("speaks") and i.get("available")]
        if speakers:
            await asyncio.gather(*(
                self._rest(
                    "POST", "/api/services/media_player/play_media",
                    json={"entity_id": s["entity_id"], "media_content_type": "text", "media_content_id": phrase},
                )
                for s in speakers
            ), return_exceptions=True)
        return {"ok": True, "speakers": [s["name"] for s in speakers], "count": len(speakers)}

    async def scene_steps(self, area: str = "") -> list[dict]:
        """Собрать шаги сценария по текущему состоянию открытых ассистенту устройств комнаты (или дома)."""
        if not self._items:
            await self.overview()
        want_area = area.strip()
        steps: list[dict] = []
        for i in self._items.values():
            if not i["control"] or i["secondary"] or not i["available"]:
                continue
            if want_area and i["area"] != want_area:
                continue
            if not want_area and not i["exposed"]:
                continue
            dom = i["domain"]
            target = {"name": i["name"], "area": i["area"]} if i["area"] else i["name"]
            if dom == "remote":
                steps.append({"tv": "power_on" if i["on"] else "power_off"})
            elif dom == "light" and i["exposed"]:
                if i["on"] and i.get("dimmable") and i.get("brightness"):
                    args = {"tool": "HassLightSet", "name": i["name"], "brightness": i["brightness"]}
                    if i["area"]:
                        args["area"] = i["area"]
                    steps.append({"home": args})
                else:
                    steps.append({"on" if i["on"] else "off": target})
            elif dom in ("switch", "fan", "humidifier", "input_boolean", "cover") and i["exposed"] and i["on"] is not None:
                steps.append({"on" if i["on"] else "off": target})
            if len(steps) >= 20:
                break
        if not steps:
            where = f"в комнате «{want_area}»" if want_area else "в доме"
            raise PanelError(f"{where} нет открытых голосовому ассистенту устройств для сохранения сцены")
        return steps

    async def report(self) -> dict:
        """Сводный отчёт по дому: температура/влажность, включённые устройства, потребление розеток и сбои."""
        full = await self.overview()
        items = full["items"]
        climate_by_room: dict[str, list[str]] = {}
        power_w = 0.0
        has_power = False
        for i in items:
            if not i["available"] or i["control"]:
                continue
            if i["kind"] in ("temperature", "humidity") and i["state"]:
                room_name = i["area"] or "Дом"
                climate_by_room.setdefault(room_name, []).append(f"{i['state']} {i['unit']}".strip())
            elif i["kind"] == "power":
                try:
                    val = float(str(i["state"]).replace(",", "."))
                except ValueError:
                    continue
                unit = i["unit"].lower()
                power_w += val * 1000.0 if unit in ("kw", "квт") else val
                has_power = True

        active = [
            {"entity_id": i["entity_id"], "name": i["name"], "area": i["area"], "domain": i["domain"]}
            for i in items if i["control"] and not i["secondary"] and i["available"] and i["on"]
        ]
        offline = [
            {"entity_id": i["entity_id"], "name": i["name"], "area": i["area"]}
            for i in items if not i["secondary"] and not i["available"]
        ]

        parts: list[str] = []
        if climate_by_room:
            parts.append("Климат: " + "; ".join(f"{r} — {', '.join(vals[:3])}" for r, vals in climate_by_room.items()) + ".")
        if active:
            shown = ", ".join(f"{a['name']}" + (f" ({a['area']})" if a["area"] else "") for a in active[:8])
            more = f" и ещё {len(active) - 8}" if len(active) > 8 else ""
            parts.append(f"Включено ({len(active)}): {shown}{more}.")
        else:
            parts.append("Сейчас все основные приборы и свет выключены.")
        if has_power:
            parts.append(f"Текущая мощность розеток: {round(power_w)} Вт.")
        if offline:
            parts.append("Не на связи: " + ", ".join(o["name"] for o in offline[:5]) + ".")

        return {
            "climate": [{"area": r, "readings": vals} for r, vals in climate_by_room.items()],
            "active": active,
            "offline": offline,
            "power_w": round(power_w, 1) if has_power else None,
            "text": " ".join(parts),
        }

    async def expose(self, entity_id: str, exposed: bool) -> dict:
        """Открыть или закрыть сущность голосовому ассистенту: от этого зависит, чем можно управлять голосом."""
        if "." not in entity_id:
            raise PanelError(f"нет такой сущности: {entity_id}")
        await self._ws({"type": "homeassistant/expose_entity", "assistants": [ASSISTANT],
                        "entity_ids": [entity_id], "should_expose": bool(exposed)})
        if entity_id in self._index:
            self._index[entity_id] = (*self._index[entity_id][:3], bool(exposed))
        self.changed()
        return {"ok": True, "exposed": bool(exposed)}

    def _clash(self, entity_id: str, change: dict, moved: bool, target: str | None) -> None:
        """Отказ, если новое имя уже носит другое устройство ассистента в той же комнате.

        В разных комнатах одинаковые имена — норма («свет» на кухне и в спальне): голос различает их по
        комнате. В одной комнате «Клод, включи торшер» с двумя торшерами не понять. moved — переносим в
        только что созданную комнату: там никого нет. Сравниваем только с открытыми ассистенту устройствами.
        """
        if moved:
            return
        entry, device = self._index[entity_id][:2]
        here = entry.get("area_id") or device.get("area_id") or None
        area = target if target is not None else change["area_id"] if "area_id" in change else here

        def title(e: dict, d: dict) -> str:
            return e.get("name") or e.get("original_name") or d.get("name_by_user") or d.get("name") or ""

        old = {same(a) for a in entry.get("aliases") or [] if a}
        final_title = (change["name"] if "name" in change else entry.get("name")) or title({**entry, "name": None}, device)
        final_aliases = [a for a in change.get("aliases", entry.get("aliases") or []) if a]
        if area != here:  # переезд: в новой комнате важны все имена устройства
            fresh = [final_title, *final_aliases]
        else:
            fresh = [change["name"]] if change.get("name") else []
            fresh += [a for a in change.get("aliases", []) if a and same(a) not in old]
        wanted = {same(n): n for n in fresh if n}
        if not wanted:
            return
        for other, (e, d, _, exposed) in self._index.items():
            if other == entity_id or not exposed or (e.get("area_id") or d.get("area_id") or None) != area:
                continue
            theirs = title(e, d)
            for n in [theirs, *(a for a in e.get("aliases") or [] if a)]:
                if same(n) in wanted:
                    where = "в этой комнате" if area else "среди устройств без комнаты"
                    raise PanelError(f"«{wanted[same(n)]}» — так уже зовут «{theirs}» {where}: голос не поймёт, "
                                     "какое из них включать. Выберите другое имя или другую комнату")

    async def update(self, entity_id: str, name: str | None = None, area_id: str | None = None,
                     new_area: str | None = None, aliases: list | None = None) -> dict:
        """Переименовать устройство, перенести в комнату (или в новую), задать имена для голоса.

        Меняется запись в реестре Home Assistant — так же, как если бы владелец правил её там. None — не трогать;
        пустое имя возвращает название производителя, пустая комната — «без комнаты».
        """
        if entity_id not in self._index:
            await self.overview()
        if entity_id not in self._index:
            raise PanelError(f"нет такого устройства на вкладке: {entity_id}")
        entry = self._index[entity_id][0]
        # Всё проверяется до первой записи в Home Assistant: иначе отказ по именам оставил бы пустую новую комнату.
        change: dict = {}
        if name is not None:
            change["name"] = clean(name, 80, "название") or None
        room = clean(new_area, 40, "комната") if new_area is not None else ""
        if not room and area_id is not None:
            if area_id and not all(c.isalnum() or c == "_" for c in area_id):
                raise PanelError("неверный идентификатор комнаты")
            change["area_id"] = area_id or None
        if aliases is not None:
            if not isinstance(aliases, list) or len(aliases) > 10:
                raise PanelError("имён для голоса — не больше десяти")
            # «Лампа» и «лампа» для голоса одно и то же, а имя, совпадающее с названием, ничего не добавляет.
            # Сравниваем только с названием от владельца: без него HA склеивает имя из устройства и сущности.
            title = (change["name"] if "name" in change else entry.get("name")) or ""
            seen, kept = {same(title)} if title else set(), []
            for a in aliases:
                n = clean(a, 60, "имя для голоса")
                if n and same(n) not in seen:
                    seen.add(same(n))
                    kept.append(n)
            keep_name = None in (entry.get("aliases") or [])  # место названия в списке HA не теряем
            change["aliases"] = [None] * keep_name + sorted(kept)
        if not change and not room:
            raise PanelError("нечего менять")
        found = None
        if room:  # «новая» комната с именем уже существующей — это она и есть: HA второй такой не создаст
            (areas,) = await self._ws({"type": "config/area_registry/list"})
            found = next((a for a in areas or [] if same(a.get("name") or "") == same(room)), None)
        self._clash(entity_id, change, moved=bool(room) and found is None, target=found["area_id"] if found else None)
        if room:
            if found is None:
                (found,) = await self._ws({"type": "config/area_registry/create", "name": room})
            change["area_id"] = found["area_id"]
        await self._ws({"type": "config/entity_registry/update", "entity_id": entity_id, **change})
        self.changed()
        await self.overview()  # индекс: живые события пойдут уже с новым именем и комнатой
        return {"ok": True, "changed": sorted(change)}

    # --- живые состояния ------------------------------------------------------------------------------

    async def live(self, publish, sleep=asyncio.sleep) -> None:
        """Держит подписку на изменения в Home Assistant и отдаёт их в publish; переподключается сам.

        Событие {"type": "home", "item": строка} — устройство изменилось; {"type": "home", "reload": true} —
        изменился состав дома или связь восстановилась: клиенту нужно перечитать снимок.
        """
        delay = 1.0
        while True:
            pending: asyncio.Task | None = None
            try:
                await self.overview()  # индекс: что показываем и где оно стоит
                async with self._socket() as ws:
                    await self._login(ws)
                    for i, kind in enumerate(("state_changed", *REGISTRY_EVENTS), 1):
                        await ws.send(json.dumps({"id": i, "type": "subscribe_events", "event_type": kind}))
                    publish({"type": "home", "reload": True})  # пока связи не было, события терялись
                    delay, self.live_ok = 1.0, True
                    log.info("живые состояния дома: подписка установлена, строк на вкладке: %d", len(self._index))

                    async def reload_soon():
                        await sleep(RELOAD_PAUSE)
                        await self.overview()
                        publish({"type": "home", "reload": True})

                    while True:
                        msg = json.loads(await ws.recv())
                        if msg.get("type") != "event":
                            continue
                        event = msg.get("event") or {}
                        if event.get("event_type") != "state_changed":
                            if pending is None or pending.done():
                                pending = asyncio.create_task(reload_soon())
                            continue
                        data = event.get("data") or {}
                        for hook in self.state_hooks:       # датчики присутствия и прочее — подписчикам
                            with contextlib.suppress(Exception):
                                hook(data.get("entity_id", ""), data.get("new_state"))
                        known, new = self._index.get(data.get("entity_id")), data.get("new_state")
                        if known is None:
                            continue  # то, чего на вкладке нет: сотни служебных датчиков
                        made = item(new, *known) if new else None
                        if made:
                            self._items[made["entity_id"]] = made
                        publish({"type": "home", "item": made} if made else {"type": "home", "reload": True})
            except asyncio.CancelledError:
                raise
            except (PanelError, OSError, TimeoutError, websockets.WebSocketException, ValueError, KeyError) as e:
                log.warning("живые состояния дома: связь потеряна (%s), повтор через %.0f с", e, delay)
            finally:
                self.live_ok = False
                if pending is not None:
                    pending.cancel()
            await sleep(delay)
            delay = min(delay * 2, 30.0)

    async def say(self, entity_id: str, text: str) -> dict:
        """Произнести текст на колонке. Только там, где это умеет сама колонка (см. SPEAKERS)."""
        if entity_id not in self._index:
            await self.overview()
        known = self._index.get(entity_id)
        if known is None or not entity_id.startswith("media_player.") or known[0].get("platform") not in SPEAKERS:
            raise PanelError("эта колонка не умеет произносить текст")
        phrase = clean(text, 300, "фраза")
        if not phrase:
            raise PanelError("нечего говорить")
        await self._rest("POST", "/api/services/media_player/play_media",
                         json={"entity_id": entity_id, "media_content_type": "text", "media_content_id": phrase})
        return {"ok": True}

    async def remote_key(self, entity_id: str, command: str, repeats: int = 1) -> dict:
        """Нажать кнопку пульта Android TV (`remote.send_command`)."""
        if not entity_id.startswith("remote."):
            raise PanelError("пульт доступен только для устройств remote.*")
        cmd = tv.KEYS.get(command) or (command if command in tv.REMOTE_COMMANDS else "")
        if not cmd:
            raise PanelError(f"неизвестная кнопка пульта: {command}")
        n = int(number(repeats, 1, 15, "повторы"))
        payload: dict = {"entity_id": entity_id, "command": cmd}
        if n > 1:
            payload["num_repeats"] = n
            payload["delay_secs"] = 0.15
        await self._rest("POST", "/api/services/remote/send_command", json=payload)
        return {"ok": True, "command": cmd}

    async def remote_app(self, entity_id: str, app: str) -> dict:
        """Открыть приложение, ссылку или запрос YouTube на телевизоре (`remote.turn_on` с `activity`)."""
        if not entity_id.startswith("remote."):
            raise PanelError("запуск приложений доступен только для устройств remote.*")
        raw = clean(app, 300, "приложение или запрос")
        if not raw:
            raise PanelError("укажите приложение или видео для запуска")
        resolved = tv.resolve_app(raw)
        if resolved:
            title, activity = resolved
        else:
            try:
                activity, title = await tv.search_youtube_url(raw)
            except tv.TVError as e:
                raise PanelError(str(e)) from e
        await self._rest("POST", "/api/services/remote/turn_on", json={"entity_id": entity_id, "activity": activity})
        return {"ok": True, "title": title, "activity": activity}

    def allowed(self, entity_id: str) -> bool:
        """Открыто ли устройство ассистенту: этим же списком ограничен «простой» профиль."""
        known = self._index.get(entity_id)
        return bool(known and known[3])

    async def reload(self, entry_id: str) -> dict:
        """Опросить службу производителя заново: так появляются устройства, добавленные в её приложении."""
        if not entry_id.isalnum():
            raise PanelError("неверный идентификатор службы")
        await self._rest("POST", f"/api/config/config_entries/entry/{entry_id}/reload")
        self.changed()
        return {"ok": True}

    # --- добавление найденного устройства: шаги мастера Home Assistant ---------------------------------

    async def flow(self, flow_id: str, answer: dict | None = None) -> dict:
        """Текущий шаг добавления (answer=None) или следующий после ответа. Подписи полей — из переводов HA."""
        if not flow_id.isalnum():
            raise PanelError("неверный идентификатор шага")
        path = f"/api/config/config_entries/flow/{flow_id}"
        step = await (self._rest("GET", path) if answer is None else self._rest("POST", path, json=answer))
        handler = step.get("handler") or ""
        texts: dict = {}
        if isinstance(handler, str) and handler:
            try:
                (got,) = await self._ws({"type": "frontend/get_translations", "language": "ru", "category": "config",
                                         "integration": [handler]})
                texts = (got or {}).get("resources") or {}
            except PanelError as e:  # без подписей шаг всё равно можно пройти
                log.warning("переводы шага %s не получены: %s", handler, e)
        if step.get("type") in ("create_entry", "abort"):
            self.changed()
        return describe(step, texts)


def field(raw: dict, label: str) -> dict:
    """Поле формы Home Assistant в простом виде: text, password, number, boolean или select."""
    selector = raw.get("selector") or {}
    kind, options = raw.get("type") or "", raw.get("options")
    if "select" in selector:
        kind, options = "select", selector["select"].get("options")
    elif "boolean" in selector:
        kind = "boolean"
    elif "number" in selector:
        kind = "number"
    elif "text" in selector:
        kind = "password" if (selector["text"] or {}).get("type") == "password" else "text"
    kind = {"string": "text", "integer": "number", "float": "number", "positive_int": "number"}.get(kind, kind)
    if kind not in ("text", "password", "number", "boolean", "select"):
        kind = "text"
    if raw.get("name") in ("password", "pin", "token", "api_key") and kind == "text":
        kind = "password"
    choices = [{"value": o[0], "label": str(o[1])} if isinstance(o, (list, tuple)) else
               {"value": o.get("value"), "label": str(o.get("label", o.get("value")))} if isinstance(o, dict) else
               {"value": o, "label": str(o)} for o in options or []] if kind == "select" else []
    default = raw.get("default", (raw.get("description") or {}).get("suggested_value"))
    return {"name": raw.get("name", ""), "label": label or raw.get("name", ""), "kind": kind,
            "required": bool(raw.get("required")), "default": default, "options": choices}


def describe(step: dict, texts: dict) -> dict:
    """Шаг мастера для приложения: что показать и что спросить."""
    handler, step_id, kind = step.get("handler") or "", step.get("step_id") or "", step.get("type") or ""
    places = step.get("description_placeholders") or {}

    def text(key: str) -> str:
        raw = texts.get(f"component.{handler}.config.{key}", "")
        for name, value in places.items():
            raw = raw.replace("{" + name + "}", str(value))
        return raw

    out = {"flow_id": step.get("flow_id", ""), "handler": handler, "type": kind, "fields": [], "choices": [],
           "title": text(f"step.{step_id}.title") or text("flow_title") or handler, "text": text(f"step.{step_id}.description"),
           "errors": [text(f"error.{e}") or str(e) for e in (step.get("errors") or {}).values()], "url": step.get("url", "")}
    if "{" in out["title"]:  # имя устройства приложение уже знает из списка найденного
        out["title"] = handler
    if kind == "form":
        out["fields"] = [field(f, text(f"step.{step_id}.data.{f.get('name')}")) for f in step.get("data_schema") or []]
    elif kind == "menu":
        options = step.get("menu_options") or []
        pairs = options.items() if isinstance(options, dict) else [(o, "") for o in options]
        out["choices"] = [{"value": k, "label": v or text(f"step.{step_id}.menu_options.{k}") or k} for k, v in pairs]
    elif kind == "create_entry":
        out["title"], out["text"] = step.get("title") or handler, "Добавлено. Откройте устройство ассистенту, чтобы управлять им голосом."
    elif kind == "abort":
        out["text"] = text(f"abort.{step.get('reason')}") or f"Не добавлено: {step.get('reason')}"
    elif kind not in ("external", "external_done", "progress", "show_progress"):
        out["text"] = out["text"] or "Этот шаг нужно пройти в самом Home Assistant."
    return out


def simple_view(overview: dict) -> dict:
    """Дом для «простого» профиля: только то, что владелец открыл ассистенту, без настроек и учётных записей."""
    items = [i for i in overview["items"] if i["control"] and i["exposed"] and not i["secondary"]]
    return {"url": "", "areas": sorted({i["area"] for i in items if i["area"]}), "rooms": [], "items": items,
            "integrations": [], "discovered": []}


def resident_view(overview: dict) -> dict:
    """Дом для жильца: все устройства и комнаты, но без учётных записей служб, найденного в сети и адреса HA."""
    return {**overview, "url": "", "rooms": [], "integrations": [], "discovered": []}
