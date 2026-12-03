"""Переговорное между своими устройствами: звонок, звук только второй стороне, завершение, чужим нельзя."""
import asyncio
import importlib
import json

import pytest
from fastapi.testclient import TestClient

from jarvis.intercom import Intercom


class Box:
    def __init__(self):
        self.texts, self.audio = [], []

    async def text(self, s):
        self.texts.append(json.loads(s))

    async def bytes(self, b):
        self.audio.append(b)

    def last(self, kind):
        return next(m for m in reversed(self.texts) if m["type"] == kind)


def test_call_relays_sound_both_ways_and_hangup_ends_it():
    async def scenario():
        hub, pc, tab = Intercom(), Box(), Box()
        a = await hub.join("pc1", "Компьютер", pc.text, pc.bytes)
        assert pc.last("peers")["peers"] == []
        await hub.join("tab1", "Планшет", tab.text, tab.bytes)
        assert pc.last("peers")["peers"] == [{"id": "tab1", "name": "Планшет", "busy": False}]
        assert await hub.call("pc1", "tab1") == ""
        assert tab.last("incoming") == {"type": "incoming", "from": "pc1", "name": "Компьютер"}
        assert pc.last("connected")["name"] == "Планшет"
        assert await hub.call("pc1", "tab1") == "уже идёт разговор"
        await hub.audio("pc1", b"\x01\x02" * 320)
        await hub.audio("tab1", b"\x03\x04" * 320)
        await hub.audio("pc1", b"x" * 40000)                       # слишком большой кусок — не пересылаем
        assert tab.audio == [b"\x01\x02" * 320] and pc.audio == [b"\x03\x04" * 320]
        assert "не в сети" in await hub.call("pc1", "nope")
        await hub.hangup("tab1")
        assert pc.last("ended")["by"] == "Планшет" and hub.peers["pc1"].with_whom == ""
        await hub.audio("pc1", b"late")
        assert tab.audio == [b"\x01\x02" * 320]                     # после «Завершить» звук не идёт
        await hub.call("tab1", "pc1")
        await hub.leave(a)                                          # компьютер закрыли посреди разговора
        assert tab.last("ended") and hub.peers["tab1"].with_whom == "" and list(hub.peers) == ["tab1"]

    asyncio.run(scenario())


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_SIMPLE_TOKEN", "")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    monkeypatch.setenv("JARVIS_CAMERAS", "")
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        yield api, client


def test_owner_device_joins_and_others_cannot(core):
    api, client = core
    with client.websocket_connect("/intercom/ws?token=t0k") as ws:
        ws.send_json({"type": "hello", "id": "pc1", "name": "Компьютер"})
        assert ws.receive_json() == {"type": "peers", "peers": []}
        ws.send_json({"type": "call", "to": "nobody"})
        assert "не в сети" in ws.receive_json()["text"]
    assert api.intercom.peers == {}
    code = client.post("/access/invite", json={"name": "Маша", "role": "resident"},
                       headers={"Authorization": "Bearer t0k"}).json()["code"]
    masha = client.post("/access/redeem", json={"code": code}).json()["token"]
    with pytest.raises(Exception):
        with client.websocket_connect(f"/intercom/ws?token={masha}") as ws:
            ws.receive_json()
