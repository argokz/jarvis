"""Новое имя ассистента: проверка в настройках, обращение по нему и применение без перезапуска ядра."""
import importlib
import json

import pytest
from fastapi.testclient import TestClient

from jarvis import overrides
from jarvis.config import Settings
from jarvis.overrides import BY_KEY, SettingsError, clean
from jarvis.voice import VoiceService
from jarvis.wake import WakeWords, parse

WAKE = BY_KEY["JARVIS_WAKE_WORDS"]
OWNER = {"Authorization": "Bearer t0k"}


@pytest.mark.parametrize("raw, saved", [
    ("клод, джарвис", "клод, джарвис"),
    (" Алиса!  ;  «Клод» ", "Алиса, Клод"),                      # знаки вокруг и «;» — убираются
    ("клод, Клод, КЛОД, джарвис", "клод, джарвис"),              # повторы без учёта регистра
    ("Алёна, алена, Алена", "Алёна"),                            # «ё» и «е» — одно имя, написание первого
    ("Claude, клод, Кloт", "Claude, клод, Кloт"),                # латиница и смесь — как написал владелец
    ("окей дом, !!!, джарвис", "окей дом, джарвис"),             # куски без букв выпадают
])
def test_wake_words_are_cleaned(raw, saved):
    assert clean(WAKE, raw) == saved


@pytest.mark.parametrize("raw", ["", "   ", " , ; ,", "!!!", "а, клод", "ну", "эй, клод", "окей",
                                 "очень длинное обращение к ассистенту из многих слов", "а" * 41,
                                 ", ".join(f"имя{i}" for i in range(11)), "клод\nджарвис"])
def test_bad_wake_words_are_refused(raw):
    with pytest.raises(SettingsError):
        clean(WAKE, raw)


def test_new_name_is_heard_around_the_command_but_not_inside_words():
    w = WakeWords(parse(clean(WAKE, "алиса, клод")))
    assert w.match("Алиса, включи свет") == "включи свет"
    assert w.match("включи свет, Алиса") == "включи свет"
    assert w.match("Алиса") == "" and w.match("АЛИСА!") == "" and w.match("алиса…") == ""
    assert w.match("Эй, Алиса, который час?") == "который час?"
    assert w.match("Клод, свет") == "свет"                                    # старое имя тоже слышно
    assert w.match("Алисамама включи") is None and w.match("Алисой включи") is None   # имя внутри слова
    assert w.match("у меня есть подруга алиса и она пришла к нам") is None             # имя посреди чужой фразы
    assert WakeWords(parse("Алёна")).match("Алена, свет") == "свет"           # «ё» распознавание пишет как «е»


def test_name_comes_from_the_first_word(monkeypatch):
    monkeypatch.setenv("JARVIS_WAKE_WORDS", "!!!, алиса, клод")
    assert Settings().assistant_name == "Алиса" and Settings().wake_list == ["алиса", "клод"]
    for empty in ("", " ; , "):  # из .env пустое не проверяется — голос не должен оглохнуть
        monkeypatch.setenv("JARVIS_WAKE_WORDS", empty)
        assert Settings().assistant_name == "Джарвис" and Settings().wake_list == ["джарвис"]
    s = Settings()
    s.rename("клод, джарвис")
    assert s.assistant_name == "Клод" and s.wake_list == ["клод", "джарвис"]


class Speech:
    enabled, local, tts_rate = True, True, 16000


def test_voice_takes_new_words_only_with_own_recognition():
    svc = VoiceService(router=None, speech=Speech(), wake=WakeWords(["джарвис"]))
    svc.set_wake(WakeWords(["алиса"]))
    assert svc.wake.match("Алиса, свет") == "свет" and svc.wake.match("Джарвис, свет") is None
    cloud = type("Cloud", (), {"enabled": True, "local": False})()
    assert VoiceService(router=None, speech=cloud, wake=WakeWords(["джарвис"])).wake is None


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    monkeypatch.setenv("JARVIS_WAKE_WORDS", "джарвис")    # как в .env; monkeypatch вернёт окружение после теста
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(overrides, "APPLIED", overrides.Applied(base={"JARVIS_WAKE_WORDS": "джарвис"}))
    import jarvis.api as api

    api = importlib.reload(api)
    api.voice.speech = Speech()  # своё распознавание: обращение ищет ядро
    api.voice.set_wake(WakeWords(api.settings.wake_list))
    with TestClient(api.app) as client:
        yield api, client, tmp_path / "settings.json"


def test_new_name_works_at_once_without_restart(core):
    api, client, target = core
    assert api.voice.wake.match("Алиса, включи свет") is None
    r = client.put("/settings", json={"changes": {"JARVIS_WAKE_WORDS": "Алиса, клод, алиса"}}, headers=OWNER)
    assert r.status_code == 200 and r.json()["changed"] == ["JARVIS_WAKE_WORDS"]
    assert r.json()["restart"] is False                                     # уже действует — перезапуск не нужен
    got = {f["key"]: f for f in r.json()["fields"]}["JARVIS_WAKE_WORDS"]
    assert (got["value"], got["source"]) == ("Алиса, клод", "app")
    assert json.loads(target.read_text())["JARVIS_WAKE_WORDS"] == "Алиса, клод"   # старое значение заменено
    assert api.voice.wake.match("Алиса, включи свет") == "включи свет"
    assert api.voice.wake.match("Джарвис, включи свет") is None             # старое имя больше не зовёт
    assert client.get("/me", headers=OWNER).json()["name"] == "Алиса"
    assert api.status.s.assistant_name == "Алиса" and "Тебя зовут Алиса" in api.router.system()

    r = client.put("/settings", json={"changes": {"JARVIS_WAKE_WORDS": None}}, headers=OWNER)  # вернуть из .env
    assert r.json()["changed"] == ["JARVIS_WAKE_WORDS"] and r.json()["restart"] is False
    assert client.get("/me", headers=OWNER).json()["name"] == "Джарвис"
    assert api.voice.wake.match("Джарвис, свет") == "свет" and api.voice.wake.match("Алиса, свет") is None


def test_other_settings_still_ask_for_restart(core):
    _, client, _ = core
    r = client.put("/settings", json={"changes": {"JARVIS_WAKE_WORDS": "клод", "JARVIS_WATCH_MIN": "15"}},
                   headers=OWNER)
    assert r.status_code == 200 and r.json()["restart"] is True


def test_bad_name_changes_nothing_and_residents_cannot_rename(core):
    api, client, target = core
    for bad in ("", " , ", "а"):
        r = client.put("/settings", json={"changes": {"JARVIS_WAKE_WORDS": bad}}, headers=OWNER)
        assert r.status_code == 400 and "Имя и слова активации" in r.json()["detail"]
    masha = api.access.redeem(api.access.invite("Маша", "resident")["code"])["token"]
    r = client.put("/settings", json={"changes": {"JARVIS_WAKE_WORDS": "маша"}},
                   headers={"Authorization": f"Bearer {masha}"})
    assert r.status_code == 403
    assert not target.exists() and api.settings.assistant_name == "Джарвис"
    assert api.voice.wake.match("Джарвис, свет") == "свет"
