"""Тесты второй очереди доработок: вложения чата, расходы и кэш, предпрослушивание голоса и тихие часы,
авторизация WebSocket первым сообщением, удаление и шаги ТВ в сценариях, вебхук умного дома и подтверждение
опасных устройств, ранжированный BM25-поиск в vault и активные задачи.
"""
from __future__ import annotations

import asyncio
import base64
import importlib
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from jarvis.agent import prepare_attachments
from jarvis.home import needs_confirm as home_needs_confirm
from jarvis.scenarios import Scenarios, parse_step
from jarvis.search import format_hits, search_vault, stem
from jarvis.speech import pcm_to_wav, wav_to_pcm
from jarvis.store import Store
from jarvis.voice import VoiceService, in_quiet_hours

OWNER = {"Authorization": "Bearer t0k"}


def test_prepare_attachments_handles_images_pdfs_and_text_and_rejects_bad_input():
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfakepng").decode("ascii")
    pdf_b64 = base64.b64encode(b"%PDF-1.4 test").decode("ascii")
    txt_b64 = base64.b64encode("Строка из файла".encode("utf-8")).decode("ascii")

    blocks, names = prepare_attachments([
        {"name": "screen.png", "mime": "image/png", "data": f"data:image/png;base64,{png_b64}"},
        {"name": "doc.pdf", "mime": "application/pdf", "data": pdf_b64},
        {"name": "notes.md", "mime": "text/markdown", "data": txt_b64},
    ])
    assert names == ["screen.png", "doc.pdf", "notes.md"]
    assert blocks[0]["type"] == "image" and blocks[0]["source"]["media_type"] == "image/png"
    assert blocks[1]["type"] == "document" and blocks[1]["source"]["media_type"] == "application/pdf"
    assert blocks[2]["type"] == "text" and "Строка из файла" in blocks[2]["text"]

    with pytest.raises(ValueError, match="не больше 4"):
        prepare_attachments([{"name": f"{i}.txt", "mime": "text/plain", "data": txt_b64} for i in range(5)])

    with pytest.raises(ValueError, match="не поддерживается"):
        prepare_attachments([{"name": "virus.exe", "mime": "application/octet-stream", "data": txt_b64}])


def test_store_spending_aggregates_days_sources_channels_and_cache_share(tmp_path):
    st = Store(tmp_path / "s.db")
    st.log("owner", "voice", "assistant", payload={
        "text": "Готово.",
        "cost_usd": 0.02,
        "tokens": {
            "input_tokens": 200,
            "output_tokens": 50,
            "cache_read_input_tokens": 800,
            "cache_creation_input_tokens": 0,
        },
    })
    st.log("owner", "app", "assistant", payload={"text": "Ответ агента.", "cost_usd": 0.15})
    st.log("owner", "code-agent", "assistant", payload={"text": "Код исправлен.", "cost_usd": 0.40})

    rep = st.spending(days=7)
    assert len(rep["days"]) == 7
    assert rep["total_usd"] == pytest.approx(0.57, abs=1e-4)
    assert rep["days"][-1]["usd"] == pytest.approx(0.57, abs=1e-4)
    assert rep["by_source"]["fast"] == pytest.approx(0.02, abs=1e-4)
    assert rep["by_source"]["agent"] == pytest.approx(0.15, abs=1e-4)
    assert rep["by_source"]["code"] == pytest.approx(0.40, abs=1e-4)
    assert rep["cache"]["hit_share"] == pytest.approx(0.8, abs=1e-3)


def test_quiet_hours_and_urgent_voice_announcements():
    assert in_quiet_hours("", datetime(2026, 11, 29, 2, 0)) is False
    assert in_quiet_hours("23:00-08:00", datetime(2026, 11, 29, 23, 30)) is True
    assert in_quiet_hours("23:00-08:00", datetime(2026, 11, 29, 3, 15)) is True
    assert in_quiet_hours("23:00-08:00", datetime(2026, 11, 29, 12, 0)) is False
    assert in_quiet_hours("13:00-15:00", datetime(2026, 11, 29, 14, 0)) is True
    assert in_quiet_hours("13:00-15:00", datetime(2026, 11, 29, 15, 0)) is False

    class FakeSpeech:
        enabled = False

    class FakeSession:
        def __init__(self):
            self.sent = []

        async def send_json(self, data):
            self.sent.append(data)

    svc = VoiceService(router=None, speech=FakeSpeech(), quiet_hours="00:00-23:59")
    sess = FakeSession()
    svc.sessions.add(sess)

    # Обычная фоновая реплика в тихие часы молчит, а тревога (urgent=True) проходит
    assert asyncio.run(svc.announce("Стирка закончена")) is False
    assert sess.sent == []
    assert asyncio.run(svc.announce("Протечка воды!", urgent=True)) is True
    assert sess.sent == [{"type": "say", "id": 0, "text": "Протечка воды!", "chime": True}]


def test_home_needs_confirm_matches_locks_and_custom_rules():
    assert home_needs_confirm("HassTurnOn", ["light.lamp", "Торшер"], ("switch.boiler", "ворота")) is False
    assert home_needs_confirm("HassTurnOn", ["switch.boiler", "Бойлер"], ("switch.boiler",)) is True
    assert home_needs_confirm("open", ["cover.garage", "Ворота гаража"], ("ворота",)) is True
    assert home_needs_confirm("on", ["lock.front_door", "Входная дверь"], (), domain="lock") is True
    assert home_needs_confirm("HassUnlock", ["Входная дверь"], ()) is True
    assert home_needs_confirm("homeassistant__GetLiveContext", ["switch.boiler"], ("switch.boiler",)) is False


def test_vault_bm25_search_matches_russian_word_forms_and_ranks_titles(tmp_path):
    vault = tmp_path / "vault"
    (vault / "20_Areas").mkdir(parents=True)
    (vault / ".obsidian").mkdir(parents=True)
    (vault / ".obsidian" / "workspace.md").write_text("# Секрет фильтра осмоса", encoding="utf-8")
    (vault / "20_Areas" / "home.md").write_text(
        "# Обслуживание фильтров на кухне\n\nВ ноябре заменили картриджи обратного осмоса и мембрану.\n",
        encoding="utf-8",
    )
    (vault / "20_Areas" / "car.md").write_text(
        "# Машина\n\nПоменять салонный фильтр весной.\n",
        encoding="utf-8",
    )

    assert stem("фильтры") == stem("фильтр")
    hits = search_vault(vault, "замена фильтра обратный осмос кухня")
    assert len(hits) >= 1
    assert hits[0].path == "20_Areas/home.md"
    assert all(".obsidian" not in h.path for h in hits)
    assert "20_Areas/home.md" in format_hits(hits)


def test_scenario_tv_step_and_delete(tmp_path):
    s1 = parse_step({"tv": "power_off"})
    assert s1.kind == "tv" and s1.args == {"action": "power_off"} and "выключить ТВ" in s1.text
    s2 = parse_step({"tv": {"action": "youtube", "query": "камин 4k"}})
    assert s2.args == {"action": "youtube", "query": "камин 4k"}

    vault = tmp_path / "vault"
    st = Store(tmp_path / "j.db")
    sc = Scenarios(vault, st)
    asyncio.run(sc.save({"name": "Кино", "phrases": ["включи кино"], "steps": [{"tv": "power_on"}, {"say": "Приятного просмотра"}]}, by_owner=True))
    assert [x.id for x in sc.load()] == ["Кино"]
    sc.delete("Кино")
    assert sc.load() == []


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_WEBHOOK_TOKEN", "wh-secret")
    monkeypatch.setenv("JARVIS_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        yield api, client, tmp_path / "vault"


def test_ws_first_message_auth_works_and_rejects_invalid_token(core):
    _, client, _ = core
    with client.websocket_connect("/events/ws") as ws:
        ws.send_json({"type": "auth", "token": "t0k"})
        hello = ws.receive_json()
        assert hello["type"] == "hello"

    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/events/ws") as ws:
            ws.send_json({"type": "auth", "token": "wrong"})
            ws.receive_json()
    assert exc.value.code == 4401


def test_webhook_speech_preview_vault_search_and_active_tasks_endpoints(core):
    api, client, vault = core
    (vault / "00_Inbox").mkdir(parents=True, exist_ok=True)
    (vault / "00_Inbox" / "water.md").write_text("# Датчик протечки\nУстановлен под раковиной.\n", encoding="utf-8")

    # 1. Вебхук отклоняет чужой токен и принимает X-Jarvis-Token + запускает сценарий
    assert client.post("/home/webhook", json={"message": "тест"}).status_code == 401
    assert client.post("/scenarios", headers=OWNER, json={
        "name": "Тревога",
        "phrases": ["проверка тревоги"],
        "steps": [{"say": "Принято"}],
    }).status_code == 200

    wh = client.post(
        "/home/webhook",
        headers={"X-Jarvis-Token": "wh-secret"},
        json={"event": "water_leak", "message": "Протечка на кухне!", "priority": 5, "scenario": "Тревога"},
    )
    assert wh.status_code == 200 and wh.json()["scenario_text"] == "Принято."

    # 2. Удаление сценария через DELETE /scenarios/{name}
    assert client.delete("/scenarios/Тревога", headers=OWNER).status_code == 200
    assert client.get("/scenarios", headers=OWNER).json() == []

    # 3. Предпрослушивание голоса TTS (возвращает WAV)
    class DummySpeech:
        enabled = True
        tts_rate = 22050

        async def synthesize(self, text: str, voice: str = "") -> bytes:
            assert voice == "baya"
            return b"\x00\x01" * 200

    api.speech = DummySpeech()
    prev = client.post("/speech/preview", headers=OWNER, json={"voice": "baya", "text": "Проверка голоса"})
    assert prev.status_code == 200 and prev.headers["content-type"].startswith("audio/wav")
    rate, pcm = wav_to_pcm(prev.content)
    assert rate == 22050 and len(pcm) == 400

    # 4. Поиск по vault, аналитика расходов и активные задачи
    hits = client.get("/vault/search", params={"q": "протечка раковина"}, headers=OWNER).json()
    assert hits and hits[0]["path"] == "00_Inbox/water.md"

    spend = client.get("/stats/spending?days=7", headers=OWNER)
    assert spend.status_code == 200 and len(spend.json()["days"]) == 7

    act = client.get("/tasks/active", headers=OWNER)
    assert act.status_code == 200 and act.json()["agent_busy"] is False
