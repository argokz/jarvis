"""Настройки из приложения поверх .env: проверка значений, ключи не читаются, файл только владельцу."""
import importlib
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

from jarvis import overrides
from jarvis.overrides import SettingsError, clean, BY_KEY

OWNER = {"Authorization": "Bearer t0k"}


@pytest.fixture
def file(tmp_path, monkeypatch):
    target = tmp_path / "data" / "settings.json"
    monkeypatch.setenv("JARVIS_SETTINGS", str(target))
    monkeypatch.setattr(overrides, "APPLIED", overrides.Applied(base={"JARVIS_MODEL": "claude-opus-5-5", "HASS_TOKEN": "из-env"}))
    return target


def test_saved_values_override_env_on_the_next_start(file):
    assert overrides.save({"JARVIS_WATCH_MIN": "10", "JARVIS_SCREEN": "true", "HASS_TOKEN": "секрет"}) == [
        "HASS_TOKEN", "JARVIS_SCREEN", "JARVIS_WATCH_MIN"]
    assert stat.S_IMODE(os.stat(file).st_mode) == 0o600                      # ключи — только владельцу машины
    env = {"JARVIS_WATCH_MIN": "5", "JARVIS_SCREEN": ""}
    overrides.apply(env, file)
    assert env == {"JARVIS_WATCH_MIN": "10", "JARVIS_SCREEN": "1", "HASS_TOKEN": "секрет"}
    assert overrides.APPLIED.base["JARVIS_WATCH_MIN"] == "5"               # .env помнится: к нему можно вернуться


def test_secrets_never_leave_and_sources_are_shown(file):
    overrides.save({"JARVIS_MODEL": "claude-haiku-5-5", "NOTION_TOKEN": "ntn_x"})
    got = {f["key"]: f for f in overrides.describe()["fields"]}
    assert "ntn_x" not in json.dumps(overrides.describe()) and "из-env" not in json.dumps(overrides.describe())
    assert got["NOTION_TOKEN"] == {**got["NOTION_TOKEN"], "set": True, "source": "app"} and "value" not in got["NOTION_TOKEN"]
    assert got["HASS_TOKEN"]["set"] is True and got["HASS_TOKEN"]["source"] == "env"
    assert (got["JARVIS_MODEL"]["value"], got["JARVIS_MODEL"]["source"]) == ("claude-haiku-5-5", "app")
    assert (got["JARVIS_EFFORT"]["value"], got["JARVIS_EFFORT"]["source"]) == ("medium", "default")
    assert overrides.describe()["restart"] is True                           # сохранено, но ещё не применено


def test_reset_returns_to_env(file):
    overrides.save({"JARVIS_MODEL": "claude-haiku-5-5"})
    assert overrides.save({"JARVIS_MODEL": None}) == ["JARVIS_MODEL"]
    got = {f["key"]: f for f in overrides.describe()["fields"]}
    assert (got["JARVIS_MODEL"]["value"], got["JARVIS_MODEL"]["source"]) == ("claude-opus-5-5", "env")
    assert overrides.describe()["restart"] is False


@pytest.mark.parametrize("key, value", [
    ("JARVIS_WATCH_MIN", "-1"), ("JARVIS_WATCH_MIN", "много"), ("JARVIS_EFFORT", "ultra"), ("JARVIS_SCREEN", "может быть"),
    ("HASS_URL", "ftp://x"), ("TELEGRAM_ALLOWED_IDS", "abc"), ("JARVIS_MODEL", "x; rm -rf"), ("NTFY_TOPIC", "a b"),
    ("JARVIS_PRINTER", "строка\\nвторая"), ("JARVIS_API_TOKEN", "свой"), ("PATH", "/tmp"),
])
def test_bad_values_and_foreign_keys_are_refused(file, key, value):
    with pytest.raises(SettingsError):
        overrides.save({key: value.replace("\\n", "\n")})
    assert not file.exists()


def test_values_are_brought_to_what_config_expects():
    assert clean(BY_KEY["JARVIS_MAX_BUDGET_USD"], " 1,5 ") == "1.5"
    assert clean(BY_KEY["JARVIS_OPEN_ROOTS"], "~/Документы\n\n/mnt/d ;") == "~/Документы;/mnt/d"
    assert clean(BY_KEY["JARVIS_HOME_LIVE"], "") == "" and clean(BY_KEY["JARVIS_HOME_LIVE"], "1") == "1"
    assert clean(BY_KEY["JARVIS_MUSIC_SOURCE"], "") == ""


def test_broken_file_does_not_stop_the_core(file):
    file.parent.mkdir(parents=True)
    file.write_text("{битый json")
    assert overrides.read(file) == {}
    file.write_text(json.dumps({"JARVIS_API_TOKEN": "подмена", "PATH": "/tmp", "JARVIS_SCREEN": 1, "JARVIS_PRINTER": "hp"}))
    assert overrides.read(file) == {"JARVIS_PRINTER": "hp"}               # чужие ключи и не-строки пропускаются


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        yield api, client, tmp_path / "settings.json"


def test_settings_endpoints_are_for_the_owner_only(core):
    api, client, target = core
    masha = api.access.redeem(api.access.invite("Маша", "resident")["code"])["token"]
    for method, path in (("get", "/settings"), ("put", "/settings"), ("post", "/settings/restart")):
        assert getattr(client, method)(path, headers={"Authorization": f"Bearer {masha}"},
                                       **({"json": {"changes": {}}} if method == "put" else {})).status_code == 403
    r = client.put("/settings", json={"changes": {"JARVIS_WATCH_MIN": "15", "ANTHROPIC_API_KEY": "sk-ant-тест"}}, headers=OWNER)
    assert r.status_code == 200 and r.json()["changed"] == ["ANTHROPIC_API_KEY", "JARVIS_WATCH_MIN"] and r.json()["restart"]
    assert "sk-ant" not in r.text and "sk-ant" not in client.get("/settings", headers=OWNER).text
    assert json.loads(target.read_text())["JARVIS_WATCH_MIN"] == "15"
    logged = next(e for e in api.store.recent(5) if e["name"] == "settings_save")
    assert "sk-ant" not in logged["payload"]                                   # в журнал — какие ключи, но не значения
    bad = client.put("/settings", json={"changes": {"JARVIS_WATCH_MIN": "-5"}}, headers=OWNER)
    assert bad.status_code == 400 and "от 0" in bad.json()["detail"]


def test_restart_outside_systemd_explains_itself(core):
    _, client, _ = core
    r = client.post("/settings/restart", headers=OWNER)
    assert r.status_code == 409 and "вручную" in r.json()["detail"]
