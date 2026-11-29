"""Тесты третьей очереди (Smart Home OS этап 2/3): телеметрия ПК и аудиовыходы, объявления на колонки,
отмена последней команды дома, снимок сцены комнаты, отчёт по дому, режимы работы (normal/focus/guests/night),
мягкий дневной лимит с переключением на быструю модель, правила-сторожа дома (протечки и открытые двери),
свои внешние MCP-серверы и вечерняя выжимка дня в `40_Journal/`.
"""
from __future__ import annotations

import asyncio
import importlib
import json
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.events import EventBus
from jarvis.homepanel import Panel
from jarvis.memory import DailyDigest
from jarvis.pc import PC
from jarvis.rules import HomeRules, parse_extra_mcp
from jarvis.scenarios import Scenarios
from jarvis.schedule import Scheduler
from jarvis.store import Store

OWNER = {"Authorization": "Bearer t0k"}


def test_pc_telemetry_audio_sinks_and_power():
    cmds: list[tuple[str, ...]] = []

    async def fake_run(*args: str, timeout: float = 3.0) -> str:
        cmds.append(args)
        if args == ("pw-dump",):
            return json.dumps([
                {
                    "type": "PipeWire:Interface:Metadata",
                    "metadata": [{"key": "default.audio.sink", "value": {"name": "alsa_output.speakers"}}],
                },
                {
                    "id": 44,
                    "type": "PipeWire:Interface:Node",
                    "info": {"props": {
                        "media.class": "Audio/Sink",
                        "node.name": "alsa_output.speakers",
                        "node.description": "Колонки стола",
                    }},
                },
                {
                    "id": 58,
                    "type": "PipeWire:Interface:Node",
                    "info": {"props": {
                        "media.class": "Audio/Sink",
                        "node.name": "bluez_output.headphones",
                        "node.description": "Наушники Sony",
                    }},
                },
                {
                    "id": 91,
                    "type": "PipeWire:Interface:Node",
                    "info": {
                        "state": "running",
                        "props": {
                            "media.class": "Stream/Input/Audio",
                            "application.name": "Telegram Desktop",
                        },
                    },
                },
            ])
        return ""

    box = PC(run=fake_run)
    tel = asyncio.run(box.telemetry())
    assert tel["enabled"] is True
    assert tel["mic_busy"] is True and tel["mic_apps"] == ["Telegram Desktop"]
    assert [(s["id"], s["default"]) for s in tel["sinks"]] == [("44", True), ("58", False)]

    msg = asyncio.run(box.set_audio_sink("Наушники"))
    assert "58" in msg and ("wpctl", "set-default", "58") in cmds
    assert "заблокирован" in asyncio.run(box.power("lock"))
    assert ("loginctl", "lock-session") in cmds


def test_panel_undo_broadcast_scene_capture_and_report():
    calls: list[tuple[str, str, dict | None]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        calls.append((req.method, req.url.path, body))
        if req.url.path == "/api/states":
            return httpx.Response(200, json=[
                {"entity_id": "light.lamp", "state": "on", "attributes": {"friendly_name": "Торшер", "brightness": 128, "supported_color_modes": ["brightness"]}},
                {"entity_id": "media_player.station", "state": "idle", "attributes": {"friendly_name": "Станция"}},
                {"entity_id": "sensor.temp", "state": "22.5", "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"}},
                {"entity_id": "sensor.plug_w", "state": "145", "attributes": {"device_class": "power", "unit_of_measurement": "W"}},
            ])
        return httpx.Response(200, json=[])

    class FakeWs:
        def __init__(self):
            self.q = [json.dumps({"type": "auth_required"})]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def recv(self):
            return self.q.pop(0)

        async def send(self, raw):
            msg = json.loads(raw)
            if msg["type"] == "auth":
                self.q.append(json.dumps({"type": "auth_ok"}))
                return
            res = {
                "config/area_registry/list": [{"area_id": "hall", "name": "Зал"}],
                "config/device_registry/list": [],
                "config/entity_registry/list": [
                    {"entity_id": "light.lamp", "area_id": "hall"},
                    {"entity_id": "media_player.station", "area_id": "hall", "platform": "yandex_station"},
                    {"entity_id": "sensor.temp", "area_id": "hall"},
                    {"entity_id": "sensor.plug_w", "area_id": "hall"},
                ],
                "homeassistant/expose_entity/list": {"exposed_entities": {"light.lamp": {"conversation": True}}},
                "config_entries/flow/progress": [],
            }[msg["type"]]
            self.q.append(json.dumps({"id": msg["id"], "type": "result", "success": True, "result": res}))

    pan = Panel("http://ha.test:8123", "tok", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                connect=lambda *a, **kw: FakeWs())
    rep = asyncio.run(pan.report())
    assert rep["power_w"] == 145.0 and "22.5 °C" in rep["text"] and "Торшер" in rep["text"]

    steps = asyncio.run(pan.scene_steps("Зал"))
    assert steps == [{"home": {"tool": "HassLightSet", "name": "Торшер", "brightness": 50, "area": "Зал"}}]

    bc = asyncio.run(pan.broadcast_say("Ужин готов!"))
    assert bc == {"ok": True, "speakers": ["Станция"], "count": 1}

    calls.clear()
    asyncio.run(pan.act("light.lamp", "off"))
    undone = asyncio.run(pan.undo())
    assert undone["action"] == "on"
    assert calls[-1] == ("POST", "/api/services/light/turn_on", {"entity_id": "light.lamp"})


def test_home_rules_hazards_open_doors_and_extra_mcp_parsing(tmp_path):
    assert parse_extra_mcp(["notes=https://mcp.example/api|confirm", "github=https://bad", "bad url"]) == [
        {"name": "notes", "url": "https://mcp.example/api", "confirm": True},
    ]

    now = [1000.0]
    spoken: list[tuple[str, bool]] = []

    async def fake_announce(text: str, *, urgent: bool = False) -> bool:
        spoken.append((text, urgent))
        return True

    st = Store(tmp_path / "r.db")
    bus = EventBus()
    rules = HomeRules(st, bus, announce=fake_announce, door_min_fn=lambda: 10.0, clock=lambda: now[0])

    # Протечка срабатывает мгновенно и с urgent=True (один раз до сброса в off)
    msg = asyncio.run(rules.inspect_item({"entity_id": "binary_sensor.leak", "kind": "moisture", "name": "Раковина", "area": "Кухня", "state": "on", "available": True}))
    assert msg and "Протечка воды" in msg
    assert asyncio.run(rules.inspect_item({"entity_id": "binary_sensor.leak", "kind": "moisture", "name": "Раковина", "area": "Кухня", "state": "on", "available": True})) is None
    assert spoken[-1][1] is True

    # Входная дверь открыта > 10 минут → напоминание в tick()
    asyncio.run(rules.inspect_item({"entity_id": "binary_sensor.door", "kind": "door", "name": "Входная дверь", "area": "Прихожая", "state": "on", "available": True}))
    assert asyncio.run(rules.tick()) == []
    now[0] += 660.0
    fired = asyncio.run(rules.tick())
    assert len(fired) == 1 and "Входная дверь" in fired[0]
    assert asyncio.run(rules.tick()) == []  # повторно не спамит, пока не закроют


def test_guests_mode_hides_personal_items_in_brief_and_daily_digest_is_idempotent(tmp_path):
    vault = tmp_path / "vault"
    (vault / "10_Projects").mkdir(parents=True)
    (vault / "10_Projects" / "alpha.md").write_text("---\ntitle: Секретный проект\nstatus: active\n---\n", encoding="utf-8")
    st = Store(tmp_path / "m.db")
    now = datetime(2026, 11, 29, 9, 0).timestamp()
    sched = Scheduler(st, clock=lambda: now)
    sched.add("reminder", datetime(2026, 11, 29, 14, 0).timestamp(), "купить подарок сюрприз")

    mode = ["normal"]
    sc = Scenarios(vault, st, scheduler=sched, clock=lambda: now, mode_fn=lambda: mode[0])
    normal_brief = asyncio.run(sc.brief())
    assert "подарок" in normal_brief and "Секретный проект" in normal_brief

    mode[0] = "guests"
    guest_brief = asyncio.run(sc.brief())
    assert "подарок" not in guest_brief and "Секретный проект" not in guest_brief

    # Вечерняя выжимка дня создаёт и идемпотентно обновляет раздел `## Итоги дня`
    st.log("owner", "app", "user", payload="Проверь состояние дома")
    st.log("owner", "app", "assistant", payload={"text": "Всё в норме.", "cost_usd": 0.012})
    dig = DailyDigest(vault, st, at_fn=lambda: "22:30", clock=lambda: datetime(2026, 11, 29, 22, 35).timestamp())
    r1 = asyncio.run(dig.tick())
    assert r1 is not None and r1["turns"] == 1
    r2 = dig.build_and_save(datetime(2026, 11, 29, 22, 40).timestamp())
    content = (vault / r2["file"]).read_text(encoding="utf-8")
    assert content.count("## Итоги дня") == 1 and "Проверь состояние дома" in content


def test_mode_and_memory_digest_api_endpoints_and_soft_budget_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_AGENT_SOFT_USD", "0.10")
    monkeypatch.setenv("JARVIS_DAILY_BUDGET_USD", "5.0")
    monkeypatch.setenv("JARVIS_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        assert client.get("/mode", headers=OWNER).json()["mode"] == "normal"
        r = client.post("/mode", headers=OWNER, json={"mode": "focus"})
        assert r.status_code == 200 and api.voice.is_quiet() is True

        dig = client.post("/memory/digest", headers=OWNER)
        assert dig.status_code == 200 and dig.json()["file"].startswith("40_Journal/")

        # Превышаем мягкий потолок агента ($0.10), но не жёсткий ($5.0) → чат отвечает через быструю модель
        api.store.log("owner", "app", "assistant", payload={"text": "ранее", "cost_usd": 0.15})

        async def fake_fast_respond(user_id: str, text: str, channel: str = "app"):
            yield f"Быстрый ответ на: {text}"

        monkeypatch.setattr(api.router, "respond", fake_fast_respond)
        chat_res = client.post("/chat", headers=OWNER, json={"text": "привет"}).json()
        assert "Быстрый ответ на: привет" in chat_res["text"]
        assert "Мягкий дневной лимит" in chat_res["text"]
