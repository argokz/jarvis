"""Телевизор Android TV (tv.py и вкладка «Дом»): включение без заставки, кнопки пульта, приложения и YouTube."""
import asyncio
import json

import httpx
import pytest

from jarvis import tv
from jarvis.homepanel import Panel, PanelError, item


def make_tv(states=None, on_call=None, entity_id=""):
    calls = []
    default_states = states if states is not None else [
        {"entity_id": "remote.zal_televizor", "state": "unknown", "attributes": {"friendly_name": "ИК ТВ", "supported_features": 0}},
        {"entity_id": "remote.tv", "state": "on", "attributes": {
            "friendly_name": "Xiaomi TV", "supported_features": 7, "current_activity": "com.google.android.youtube.tv",
        }},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        calls.append((req.method, req.url.path, body))
        if on_call:
            got = on_call(req.method, req.url.path, body)
            if got is not None:
                return got
        if req.url.path == "/api/states":
            return httpx.Response(200, json=default_states)
        if req.url.path.startswith("/api/states/"):
            eid = req.url.path.removeprefix("/api/states/")
            found = next((s for s in default_states if s["entity_id"] == eid), None)
            return httpx.Response(200, json=found) if found else httpx.Response(404, text="not found")
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return tv.TV("http://ha.test:8123", "tok", entity_id=entity_id, client=client), calls


def test_app_resolution_and_titles():
    assert tv.app_title("com.google.android.youtube.tv") == "YouTube"
    assert tv.app_title("ru.kinopoisk.tv") == "Кинопоиск"
    assert tv.resolve_app("кинопоиск") == ("Кинопоиск", "https://hd.kinopoisk.ru")
    assert tv.resolve_app("Ютуб") == ("YouTube", "https://www.youtube.com")
    assert tv.resolve_app("https://example.com/live") == ("example.com", "https://example.com/live")
    assert tv.resolve_app("ru.ivi.client") == ("Иви", "ru.ivi.client")
    assert tv.resolve_app("неизвестное приложение со словами") is None


def test_tv_skips_empty_ir_remotes_and_controls_android_tv(monkeypatch):
    t, calls = make_tv()
    assert asyncio.run(t.call({"action": "status"})) == "Xiaomi TV: включён, открыто: YouTube."
    assert asyncio.run(t.call({"action": "power_off"})) == "Выключил телевизор."
    assert calls[-1] == ("POST", "/api/services/remote/turn_off", {"entity_id": "remote.tv"})

    assert asyncio.run(t.call({"action": "key", "key": "vol_down", "repeats": 3})) == "Готово."
    assert calls[-1] == ("POST", "/api/services/remote/send_command", {
        "entity_id": "remote.tv", "command": "VOLUME_DOWN", "num_repeats": 3, "delay_secs": 0.15,
    })

    assert asyncio.run(t.call({"action": "app", "app": "Кинопоиск"})) == "Открыл Кинопоиск на телевизоре."
    assert calls[-1] == ("POST", "/api/services/remote/turn_on", {
        "entity_id": "remote.tv", "activity": "https://hd.kinopoisk.ru",
    })

    async def fake_search(q):
        return "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "Клип (Канал)"

    monkeypatch.setattr(tv, "search_youtube_url", fake_search)
    assert asyncio.run(t.call({"action": "youtube", "query": "клип"})) == "Включил на телевизоре: Клип (Канал)."
    assert calls[-1] == ("POST", "/api/services/remote/turn_on", {
        "entity_id": "remote.tv", "activity": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    })


def test_panel_shows_android_tv_remote_and_hides_ir_stub(monkeypatch):
    ir = item({"entity_id": "remote.zal_tv", "state": "unknown", "attributes": {"supported_features": 0}}, {}, {}, "Зал", False)
    assert ir is None
    smart = item({
        "entity_id": "remote.tv", "state": "on",
        "attributes": {"friendly_name": "Xiaomi TV", "supported_features": 7, "current_activity": "ru.kinopoisk.tv"},
    }, {}, {}, "Зал", True)
    assert smart["tv"] is True and smart["on"] is True and smart["activity"] == "Кинопоиск"

    calls = []
    panel = Panel("http://ha.test:8123", "tok", client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: calls.append((req.url.path, json.loads(req.content))) or httpx.Response(200, json={})),
    ))
    assert asyncio.run(panel.remote_key("remote.tv", "home")) == {"ok": True, "command": "HOME"}
    assert calls[-1] == ("/api/services/remote/send_command", {"entity_id": "remote.tv", "command": "HOME"})
    assert asyncio.run(panel.remote_app("remote.tv", "YouTube"))["activity"] == "https://www.youtube.com"
    with pytest.raises(PanelError):
        asyncio.run(panel.remote_key("light.lamp", "home"))
