"""Название, комната и имена для голоса: от кнопки «Сохранить» до того, что слышит голос.

Поддельный Home Assistant здесь с памятью: правка реестра меняет и то, что отдаёт вкладке WebSocket, и то,
что MCP-сервер Assist показывает роутеру («- names: Название, имя для голоса» — так HA перечисляет устройства).
"""
import asyncio
import importlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.home import Home
from jarvis.homepanel import Panel, PanelError, item

TOOLS = [{"name": "intent__HassTurnOn", "description": "Turns on", "inputSchema": {"type": "object"}}]


class FakeHA:
    """Реестры комнат и сущностей, состояния и MCP Assist поверх одних и тех же данных."""

    def __init__(self):
        self.areas = [{"area_id": "hall", "name": "Зал"}, {"area_id": "kitchen", "name": "Кухня"}]
        self.entities = {"light.lamp": {"entity_id": "light.lamp", "device_id": None, "area_id": "hall",
                                        "config_entry_id": "E1", "name": None, "original_name": "Лампочка", "aliases": []}}
        self.exposed = {"light.lamp": {"conversation": True}}
        self.ws: list[dict] = []     # команды, дошедшие до HA по WebSocket
        self.mcp: list[str] = []     # вызовы MCP

    # --- WebSocket ---
    def command(self, msg: dict):
        kind = msg["type"]
        if kind == "config/area_registry/list":
            return list(self.areas)
        if kind == "config/area_registry/create":
            if any(a["name"].casefold() == msg["name"].casefold() for a in self.areas):
                raise ValueError(f"The name {msg['name']} is already in use")
            made = {"area_id": msg["name"].lower().replace(" ", "_") + "_id", "name": msg["name"]}
            self.areas.append(made)
            return made
        if kind == "config/device_registry/list":
            return []
        if kind == "config/entity_registry/list":
            return [dict(e) for e in self.entities.values()]
        if kind == "homeassistant/expose_entity/list":
            return {"exposed_entities": self.exposed}
        if kind == "config_entries/flow/progress":
            return []
        if kind == "config/entity_registry/update":
            entry = self.entities[msg["entity_id"]]
            entry.update({k: v for k, v in msg.items() if k in ("name", "area_id", "aliases")})
            return {"entity_entry": dict(entry)}
        raise AssertionError(kind)

    def socket(self, address, **kw):
        ha = self

        class Socket:
            def __init__(self):
                self.inbox = [json.dumps({"type": "auth_required"})]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def recv(self):
                return self.inbox.pop(0)

            async def send(self, raw):
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    self.inbox.append(json.dumps({"type": "auth_ok"}))
                    return
                ha.ws.append(msg)
                try:
                    reply = {"success": True, "result": ha.command(msg)}
                except ValueError as e:
                    reply = {"success": False, "error": {"code": "invalid_info", "message": str(e)}}
                self.inbox.append(json.dumps({"id": msg["id"], "type": "result", **reply}))

        return Socket()

    # --- REST: состояние пишется с прежним friendly_name, будто HA ещё не успел его переписать ---
    def rest(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/states":
            return httpx.Response(200, json=[{"entity_id": "light.lamp", "state": "on",
                                              "attributes": {"friendly_name": "Лампочка", "supported_color_modes": ["hs"]}}])
        if request.url.path == "/api/config/config_entries/entry":
            return httpx.Response(200, json=[{"entry_id": "E1", "domain": "tuya", "title": "Tuya", "state": "loaded"}])
        return httpx.Response(200, json=[])

    # --- MCP Assist: обзор устройств так, как его строит HA (имя, потом имена для голоса) ---
    def overview(self) -> str:
        lines = ["Static Context: An overview of the areas and the devices in this smart home:"]
        for eid, e in self.entities.items():
            if not (self.exposed.get(eid) or {}).get("conversation"):
                continue
            names = ", ".join([e["name"] or e["original_name"], *(a for a in e["aliases"] if a)])
            area = next((a["name"] for a in self.areas if a["area_id"] == e["area_id"]), "")
            lines += [f"- names: {names}", f"  domain: {eid.split('.')[0]}", f"  areas: {area}"]
        return "\n".join(lines)

    def mcp_handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.mcp.append(body["method"])
        result = {"tools/list": {"tools": TOOLS}, "prompts/list": {"prompts": [{"name": "Assist"}]},
                  "prompts/get": {"messages": [{"role": "assistant", "content": {"type": "text", "text": self.overview()}}]}
                  }[body["method"]]
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    def panel(self) -> Panel:
        return Panel("http://ha.test:8123", "tok", client=httpx.AsyncClient(transport=httpx.MockTransport(self.rest)),
                     connect=self.socket)

    def home(self, clock=lambda: 0.0) -> Home:
        return Home("http://ha.test:8123", "tok", client=httpx.AsyncClient(transport=httpx.MockTransport(self.mcp_handler)),
                    clock=clock)

    def updates(self) -> list[dict]:
        return [m for m in self.ws if m["type"] == "config/entity_registry/update"]


def lamp(overview: dict) -> dict:
    return next(i for i in overview["items"] if i["entity_id"] == "light.lamp")


# --- панель ------------------------------------------------------------------------------------------

def test_list_and_live_rows_show_the_new_name_room_and_voice_names_right_after_saving():
    ha = FakeHA()
    panel = ha.panel()

    async def go():
        await panel.update("light.lamp", name="Торшер у дивана", new_area="Кабинет", aliases=["торшер", "ночник"])
        return await panel.overview()

    row = lamp(asyncio.run(go()))
    # имя — из реестра, хотя состояние ещё со старым friendly_name
    assert (row["name"], row["area"], row["aliases"], row["renamed"]) == ("Торшер у дивана", "Кабинет", ["ночник", "торшер"], True)
    assert {"area_id": "кабинет_id", "name": "Кабинет"} in ha.areas
    # следующее событие подписки (state_changed) соберётся из обновлённого индекса — тоже с новым
    live = item({"entity_id": "light.lamp", "state": "off", "attributes": {"friendly_name": "Лампочка"}}, *panel._index["light.lamp"])
    assert (live["name"], live["area"], live["aliases"]) == ("Торшер у дивана", "Кабинет", ["ночник", "торшер"])


def test_voice_names_that_repeat_or_match_the_name_are_dropped():
    ha = FakeHA()
    panel = ha.panel()
    asyncio.run(panel.update("light.lamp", name="Торшер", aliases=["торшер", " Ночник ", "ночник", "НОЧНИК", "лампа  у  дивана",
                                                                  "Лампа у дивана"]))
    assert ha.updates()[-1]["aliases"] == ["Ночник", "лампа у дивана"]   # первое написание остаётся
    asyncio.run(panel.update("light.lamp", aliases=["ТОРШЕР", "свет"]))   # название уже задано раньше
    assert ha.updates()[-1]["aliases"] == ["свет"]
    asyncio.run(panel.update("light.lamp", aliases=[]))                   # пустой список убирает все имена
    assert ha.updates()[-1]["aliases"] == [] and lamp(asyncio.run(panel.overview()))["aliases"] == []


def test_reset_name_returns_the_vendor_one_and_frees_it_as_a_voice_name():
    ha = FakeHA()
    panel = ha.panel()
    asyncio.run(panel.update("light.lamp", name="Торшер"))
    asyncio.run(panel.update("light.lamp", name="   ", aliases=["Торшер"]))  # пробелы — тоже пустое имя
    assert ha.updates()[-1]["name"] is None and ha.updates()[-1]["aliases"] == ["Торшер"]
    row = lamp(asyncio.run(panel.overview()))
    assert (row["name"], row["renamed"]) == ("Лампочка", False)


def test_home_assistant_name_placeholder_in_aliases_is_kept_but_not_shown():
    """Новые версии HA держат в списке имён None — место самого названия. Показывать его нельзя, терять — тоже."""
    ha = FakeHA()
    ha.entities["light.lamp"]["aliases"] = [None, "ночник"]
    panel = ha.panel()
    assert lamp(asyncio.run(panel.overview()))["aliases"] == ["ночник"]
    asyncio.run(panel.update("light.lamp", aliases=["ночник", "бра"]))
    assert ha.updates()[-1]["aliases"] == [None, "бра", "ночник"]


def test_a_new_room_with_an_existing_name_reuses_that_room():
    ha = FakeHA()
    panel = ha.panel()
    asyncio.run(panel.update("light.lamp", new_area=" кухня "))
    assert not any(m["type"] == "config/area_registry/create" for m in ha.ws)
    assert ha.updates()[-1]["area_id"] == "kitchen" and len(ha.areas) == 2
    asyncio.run(panel.update("light.lamp", new_area="Кабинет", area_id="hall"))  # новая комната важнее выбранной
    assert ha.updates()[-1]["area_id"] == "кабинет_id"


@pytest.mark.parametrize("kw, text", [
    ({"new_area": "Кабинет", "aliases": ["а"] * 11}, "не больше десяти"),
    ({"new_area": "Кабинет", "aliases": ["я" * 61]}, "не длиннее 60"),
    ({"new_area": "Кабинет", "name": "я" * 81}, "не длиннее 80"),
    ({"new_area": "я" * 41}, "не длиннее 40"),
    ({"name": "Лампа\x07"}, "только буквы"),
    ({"name": None, "area_id": None, "new_area": "  ", "aliases": None}, "нечего менять"),
])
def test_a_refused_edit_leaves_home_assistant_untouched(kw, text):
    """Отказ — до первой записи в HA: раньше комната создавалась, а потом правка падала на именах."""
    ha = FakeHA()
    panel = ha.panel()
    with pytest.raises(PanelError, match=text):
        asyncio.run(panel.update("light.lamp", **kw))
    assert not [m for m in ha.ws if not m["type"].endswith("/list") and m["type"] != "config_entries/flow/progress"]
    assert len(ha.areas) == 2


def with_neighbours() -> FakeHA:
    """Лампа в зале, рядом бра «Ночник» (имя для голоса «бра»), в кухне «Свет», и скрытый от ассистента «Торшер»."""
    ha = FakeHA()
    for eid, area, original, aliases, shown in (("light.wall", "hall", "Ночник", ["бра"], True),
                                                 ("light.kitchen", "kitchen", "Свет", [], True),
                                                 ("light.spare", "hall", "Торшер", [], False)):
        ha.entities[eid] = {"entity_id": eid, "device_id": None, "area_id": area, "config_entry_id": "E1",
                            "name": None, "original_name": original, "aliases": aliases}
        ha.exposed[eid] = {"conversation": shown}
    plain = ha.rest

    def rest(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/states":
            return httpx.Response(200, json=[{"entity_id": eid, "state": "on", "attributes": {"friendly_name": e["original_name"]}}
                                             for eid, e in ha.entities.items()])
        return plain(request)
    ha.rest = rest
    return ha


@pytest.mark.parametrize("kw, who", [
    ({"aliases": ["Бра"]}, "Ночник"),                   # имя для голоса соседа
    ({"aliases": ["ночник"]}, "Ночник"),                # название соседа
    ({"name": "  НОЧНИК "}, "Ночник"),                  # своё название — как у соседа
    ({"area_id": "kitchen", "aliases": ["свет"]}, "Свет"),  # переезд: в новой комнате имя уже занято
    ({"new_area": "кухня", "name": "Свет"}, "Свет"),     # «новая» комната, которая уже есть
])
def test_one_voice_name_cannot_point_to_two_devices_in_one_room(kw, who):
    ha = with_neighbours()
    panel = ha.panel()
    with pytest.raises(PanelError, match=f"так уже зовут «{who}».*голос не поймёт"):
        asyncio.run(panel.update("light.lamp", **kw))
    assert ha.updates() == [] and len(ha.areas) == 2


def test_same_voice_name_in_another_room_or_on_a_hidden_device_is_fine():
    ha = with_neighbours()
    panel = ha.panel()
    asyncio.run(panel.update("light.lamp", aliases=["свет"]))        # «Свет» — на кухне, лампа — в зале
    asyncio.run(panel.update("light.lamp", aliases=["свет", "торшер"]))  # «Торшер» в зале скрыт от ассистента
    asyncio.run(panel.update("light.lamp", new_area="Кабинет", name="Ночник"))  # в новой комнате никого нет
    assert ha.updates()[-1]["name"] == "Ночник"
    # старое совпадение не мешает другим правкам: «бра» соседа не трогаем, меняя только комнату обратно
    ha.entities["light.wall"]["area_id"] = "кабинет_id"
    asyncio.run(panel.overview())
    with pytest.raises(PanelError, match="так уже зовут «Ночник» в этой комнате"):
        asyncio.run(panel.update("light.lamp", aliases=["свет", "торшер", "бра"]))


# --- что видит голос ---------------------------------------------------------------------------------

async def test_voice_sees_a_new_voice_name_on_the_very_next_phrase():
    """Без сброса роутер ещё до часа брал бы прежний список, а первая реплика после сброса кэша — всё равно старый."""
    ha = FakeHA()
    home = ha.home()
    _, before = await home.context()
    assert "- names: Лампочка\n" in before + "\n"
    ha.entities["light.lamp"]["aliases"] = ["торшер"]  # владелец добавил имя в приложении
    home.invalidate()
    _, after = await home.context()                     # та же секунда: TTL не истёк, но список новый
    assert "- names: Лампочка, торшер" in after
    calls = len(ha.mcp)
    assert (await home.context())[1] == after and len(ha.mcp) == calls  # дальше снова из кэша


async def test_a_load_started_before_the_change_does_not_bring_the_old_list_back():
    ha = FakeHA()
    now = [0.0]
    home = ha.home(clock=lambda: now[0])
    await home.context()
    now[0] = 301                                        # список устарел: реплика берёт прежний, новый грузится в фоне
    gate = asyncio.Event()
    real = home._rpc

    async def slow(method, params=None, timeout=2.0):
        if method == "prompts/get" and not gate.is_set():
            await gate.wait()                           # фоновая загрузка застряла на старом обзоре
            return {"messages": [{"role": "assistant", "content": {"type": "text", "text": "- names: Лампочка"}}]}
        return await real(method, params, timeout)

    home._rpc = slow
    await home.context()
    await asyncio.sleep(0)
    ha.entities["light.lamp"]["aliases"] = ["торшер"]
    home.invalidate()
    gate.set()
    _, fresh = await home.context()
    await home._refresh                                 # старая фоновая загрузка закончилась позже
    assert "торшер" in fresh and "торшер" in (await home.context())[1]


async def test_after_a_change_a_down_home_assistant_still_leaves_the_old_list():
    ha = FakeHA()
    home = ha.home()
    first = await home.context()
    home._client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("нет"))))
    home.invalidate()
    assert await home.context() == first                # HA лёг — голос работает по прежнему списку


# --- через HTTP API: владелец меняет, жильцу и простому профилю нельзя ----------------------------------

@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_SIMPLE_TOKEN", "s1mple")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        ha = FakeHA()
        # подменяем только связь с HA: панель и дом — те же объекты, что связаны в api.py
        made = ha.panel()
        api.panel.url, api.panel.token, api.panel.enabled = made.url, made.token, True
        api.panel._client, api.panel._connect = made._client, made._connect
        api.home.url, api.home.token, api.home.enabled = "http://ha.test:8123/api/mcp/assist", "tok", True
        api.home._client = ha.home()._client
        yield api, client, ha


OWNER = {"Authorization": "Bearer t0k"}


def test_owner_saves_and_the_list_and_the_voice_see_it_at_once(core):
    api, client, ha = core
    assert "торшер" not in asyncio.run(api.home.context())[1]
    r = client.post("/home/entity/light.lamp/settings", headers=OWNER,
                    json={"name": "Лампа у дивана", "new_area": "Кабинет", "aliases": ["торшер"]})
    assert r.status_code == 200 and r.json() == {"ok": True, "changed": ["aliases", "area_id", "name"]}
    row = lamp(client.get("/home", headers=OWNER).json())
    assert (row["name"], row["area"], row["aliases"]) == ("Лампа у дивана", "Кабинет", ["торшер"])
    _, overview = asyncio.run(api.home.context())
    assert "- names: Лампа у дивана, торшер" in overview and "areas: Кабинет" in overview
    assert any(e["name"] == "home_settings" for e in api.store.recent(5))


def test_bad_edit_is_a_readable_400(core):
    _, client, ha = core
    r = client.post("/home/entity/light.lamp/settings", headers=OWNER, json={"aliases": ["а"] * 11})
    assert r.status_code == 400 and r.json()["detail"] == "имён для голоса — не больше десяти"
    r = client.post("/home/entity/light.lamp/settings", headers=OWNER, json={})
    assert r.status_code == 400 and r.json()["detail"] == "нечего менять"
    assert not ha.updates()


def test_residents_and_the_simple_profile_cannot_rename(core):
    api, client, ha = core
    code = client.post("/access/invite", json={"name": "Маша", "role": "resident"}, headers=OWNER).json()["code"]
    masha = {"Authorization": "Bearer " + client.post("/access/redeem", json={"code": code}).json()["token"]}
    body = {"name": "Торшер", "aliases": ["торшер"]}
    for who in (masha, {"Authorization": "Bearer s1mple"}):
        assert client.post("/home/entity/light.lamp/settings", headers=who, json=body).status_code == 403
        assert client.post("/home/entity/light.lamp/expose", headers=who, json={"exposed": False}).status_code == 403
    assert client.post("/home/entity/light.lamp/settings", json=body).status_code == 401
    assert not ha.updates() and not any(m["type"] == "homeassistant/expose_entity" for m in ha.ws)
    assert client.get("/home", headers=masha).status_code == 200   # смотреть жильцу можно
