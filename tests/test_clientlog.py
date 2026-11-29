"""Журнал ошибок приложения: только нужные поля, без токенов, с пределом частоты и ротацией."""
import json

from jarvis import clientlog
from jarvis.clientlog import ClientLog, clean


def test_fields_are_cut_and_tokens_removed():
    got = clean({"where": "microphone", "name": "NotAllowedError", "message": "x" * 900,
                 "url": "http://127.0.0.1:8010/app/?token=abc#avatar", "stack": "Bearer s3cr3t at f()",
                 "extra": {"a": 1}, "level": "fatal", "evil": "не нужно"})
    assert "evil" not in got and len(got["message"]) == 500 and got["level"] == "error"
    assert got["url"] == "http://127.0.0.1:8010/app/#avatar" and "s3cr3t" not in got["stack"]
    assert got["extra"] == '{"a": 1}'
    assert "abc" not in json.dumps(clean({"message": "ws://x/events/ws?token=abc failed"}))


def test_writes_jsonl_and_reads_back_newest_first(tmp_path):
    log = ClientLog(tmp_path / "logs" / "client.jsonl", clock=lambda: 100.0)
    log.write({"where": "a", "message": "первая"}, "127.0.0.1", "owner")
    log.write({"where": "b", "message": "вторая", "level": "warn"}, "127.0.0.1", "resident:3")
    got = log.recent()
    assert [r["message"] for r in got] == ["вторая", "первая"] and got[0]["who"] == "resident:3" and got[0]["level"] == "warn"


def test_rate_limit_per_source():
    log = ClientLog(None, clock=lambda: 0.0)
    assert all(log.allowed("1.2.3.4") for _ in range(clientlog.PER_MINUTE))
    assert not log.allowed("1.2.3.4") and log.allowed("5.6.7.8")


def test_rotation_keeps_three_files(tmp_path, monkeypatch):
    monkeypatch.setattr(clientlog, "MAX_BYTES", 200)
    path = tmp_path / "client.jsonl"
    log = ClientLog(path)
    for i in range(40):
        log.write({"message": f"сообщение {i} " + "я" * 30}, "x", "owner")
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["client.jsonl", "client.jsonl.1", "client.jsonl.2"]
    assert path.stat().st_size < 400


import importlib  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "data" / "j.db"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        yield api, client, tmp_path / "data" / "logs" / "client.jsonl"


def test_app_errors_are_written_even_before_sign_in_and_read_by_the_owner(core):
    api, client, path = core
    assert client.post("/client-log", json={"where": "signin", "message": "код не подошёл"}).json() == {"ok": True}
    client.post("/client-log", json={"where": "microphone", "name": "NotAllowedError", "message": "denied"},
                headers={"Authorization": "Bearer t0k"})
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(r["who"], r["where"]) for r in rows] == [("anonymous", "signin"), ("owner", "microphone")]
    assert client.get("/client-log").status_code == 401
    assert client.get("/client-log", headers={"Authorization": "Bearer t0k"}).json()[0]["where"] == "microphone"
    assert client.post("/client-log", content=b"[1]").status_code == 400
    assert client.post("/client-log", content=b"x" * 20_000).status_code == 413


def test_voice_events_reach_only_the_owner(core):
    api, client, _ = core
    masha = api.access.redeem(api.access.invite("Маша", "resident")["code"])["token"]
    assert api.voice.watch == api.bus.publish
    with client.websocket_connect(f"/events/ws?token={masha}") as resident, client.websocket_connect("/events/ws?token=t0k") as owner:
        resident.receive_json(), owner.receive_json()
        api.bus.publish({"type": "voice", "state": "thinking", "user": "личный вопрос"})
        api.bus.publish({"type": "alert", "state": "ringing", "id": 1})
        assert owner.receive_json()["type"] == "voice"
        assert resident.receive_json()["type"] == "alert"   # разговоры жильцу не показываются
