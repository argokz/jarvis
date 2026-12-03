"""Системные уведомления приложения на Android: очередь в ядре и долгий опрос /notify/poll."""
import asyncio
import importlib

import pytest
from fastapi.testclient import TestClient

from jarvis.notify import AppInbox, Notifier


def test_first_poll_only_learns_where_to_start_then_gets_new_ones():
    async def scenario():
        box = AppInbox(keep=3)
        box.add("Jarvis", "старое")
        assert await box.wait(-1, 0) == [] and box.last == 1          # первый запрос — без старого
        waiter = asyncio.ensure_future(box.wait(1, 5))
        await asyncio.sleep(0.01)
        assert not waiter.done()                                     # нового нет — ждём
        box.add("📹 Улица", "Мама", 4)
        got = await asyncio.wait_for(waiter, 1)
        assert [(i["id"], i["title"], i["text"]) for i in got] == [(2, "📹 Улица", "Мама")]
        assert await box.wait(1, 0.01) == got                         # не ждём, если уже есть
        assert await box.wait(99, 0) == []                            # ядро перезапускалось — старое не повторяем
        for n in range(5):
            box.add("x", str(n))
        assert len(box.items) == 3                                    # хранится немного

    asyncio.run(scenario())


def test_notifier_feeds_the_app_but_respects_focus_mode():
    async def scenario():
        n = Notifier()
        await n.send("Напоминание: позвонить", title="Jarvis")
        n.focus_mode = lambda: True
        await n.send("неважное", priority=3)
        await n.send("тревога", priority=5)
        await n.confirm("c1", "Удалить файл?", "report.pdf", buttons=False)
        await n.alert(7, "Будильник 7:00")
        return [(i["title"], i["text"], i["kind"]) for i in n.app.items]

    assert asyncio.run(scenario()) == [
        ("Jarvis", "Напоминание: позвонить", "info"), ("Jarvis", "тревога", "info"),
        ("Нужно подтверждение", "Удалить файл?\nreport.pdf", "confirm"), ("🔔 Jarvis", "Будильник 7:00", "alarm")]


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


def test_poll_endpoint_is_for_the_owner(core):
    api, client = core
    assert client.get("/notify/poll").status_code == 401
    h = {"Authorization": "Bearer t0k"}
    first = client.get("/notify/poll?since=-1&wait=0", headers=h).json()
    assert first == {"items": [], "last": 0}
    api.notifier.app.add("📹 Улица", "незнакомый человек", 4)
    got = client.get("/notify/poll?since=0&wait=0", headers=h).json()
    assert got["last"] == 1 and got["items"][0]["text"] == "незнакомый человек"
    assert client.post("/notify/test", headers=h).json()["id"] == 2
