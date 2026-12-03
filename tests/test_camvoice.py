"""Камеры голосом: показать на экране, повернуть, звук, микрофон, снимок, подсветка — один инструмент camera."""
import asyncio
import importlib

import pytest
from fastapi.testclient import TestClient

from jarvis import camvoice
from jarvis.cameras import Cameras, CameraError
from jarvis.camvoice import TOOL, CameraVoice
from jarvis.recorder import Recorder


class FakeCtl:
    calls: list = []

    def __init__(self, host, user, password):
        self.host = host

    async def move(self, d, hold=False):
        FakeCtl.calls.append(("move", d))

    async def preset(self, act, n):
        FakeCtl.calls.append(("preset", act, n))

    async def set(self, key, value):
        FakeCtl.calls.append((key, value))
        return {}


@pytest.fixture
def cv(tmp_path, monkeypatch):
    monkeypatch.setattr(camvoice.hichip, "HiChip", FakeCtl)
    FakeCtl.calls = []
    cams = Cameras(tmp_path / "c.json")
    cam = cams.save_ip({"name": "Улица", "host": "192.168.0.93", "path": "/12", "user": "admin", "password": "pw"})
    rec = Recorder(tmp_path / "rec", clock=lambda: 100.0)
    rec.configure({cam.id: ("Улица", "u", "s")})
    shown = []

    async def probe(url, width=640):
        assert url.endswith("/11") and width == 1920              # снимок — из основного потока, в полный размер
        return b"\xff\xd8big"

    return CameraVoice(cams, rec, shown.append, probe=probe, clock=lambda: 1764600000.0), cam, rec, shown


def run(c):
    return asyncio.run(c)


def test_show_and_sound_go_to_the_screen_as_events(cv):
    v, cam, _rec, shown = cv
    assert run(v.call({"action": "show"})) == "Показываю «Улица»."
    assert shown[-1] == {"type": "show", "what": "camera", "camera": cam.id, "name": "Улица", "device": "",
                         "channel": "voice", "sound": None}
    run(v.call({"action": "sound_on", "device": "Планшет"}, "app"))
    assert shown[-1]["sound"] is True and shown[-1]["device"] == "планшет" and shown[-1]["channel"] == "app"
    assert run(v.call({"action": "recordings"})) == "Открываю записи камеры «Улица»."
    assert shown[-1]["what"] == "recordings"
    with pytest.raises(CameraError, match="нет камеры"):
        run(v.call({"action": "show", "camera": "гараж"}))


def test_on_the_tv_the_app_is_opened_first_and_the_show_repeated(cv, monkeypatch):
    v, cam, _rec, shown = cv
    monkeypatch.setattr(camvoice, "TV_REPEAT", (0.0, 0.0))
    woke = []

    async def wake():
        woke.append(1)
        return True
    v.wake_tv = wake

    async def go():
        await v.call({"action": "show", "device": "на телевизоре"})
        await asyncio.gather(*v._tasks)
        await v.call({"action": "show", "device": "планшет"})
    asyncio.run(go())
    assert woke == [1]                                        # только для телевизора
    assert [e["device"] for e in shown] == ["на телевизоре"] * 3 + ["планшет"]   # и повтор, пока приложение подключается


def test_last_show_is_kept_for_apps_that_connect_late(cv):
    v, cam, _rec, shown = cv
    now = [1000.0]
    v._clock = lambda: now[0]
    assert v.recent_show() is None
    run(v.call({"action": "show", "device": "телевизор"}))
    assert v.recent_show() == shown[-1] and v.recent_show()["device"] == "телевизор"
    now[0] += 25
    assert v.recent_show() is None                          # старое не показываем


def test_turning_mutes_the_detector_and_other_controls_reach_the_camera(cv):
    v, cam, rec, _ = cv
    assert run(v.call({"action": "left"})) == "Повернул камеру влево."
    assert FakeCtl.calls[-1] == ("move", "left") and rec.cams[cam.id].mute_until == 108.0
    run(v.call({"action": "preset", "number": 2}))
    assert FakeCtl.calls[-1] == ("preset", "goto", 2)
    assert run(v.call({"action": "mic_off"})) == "Микрофон камеры выключен."
    assert FakeCtl.calls[-1] == ("audio", False)
    run(v.call({"action": "night_on"}))
    assert FakeCtl.calls[-1] == ("infrared", "open")
    with pytest.raises(CameraError, match="не знаю"):
        run(v.call({"action": "explode"}))


def test_snapshot_is_saved_full_size_and_shown(cv):
    v, cam, rec, shown = cv
    assert run(v.call({"action": "snapshot"})) == "Снимок с камеры «Улица» сохранён."
    files = list((rec.root / cam.id / "snapshots").glob("*.jpg"))
    assert len(files) == 1 and files[0].read_bytes() == b"\xff\xd8big"
    assert shown[-1]["what"] == "snapshot" and shown[-1]["file"] == files[0].name


def test_tool_lists_every_action_for_the_router():
    assert TOOL["name"] == "camera" and set(TOOL["input_schema"]["properties"]["action"]["enum"]) >= {
        "show", "left", "right", "recordings", "sound_on", "mic_off", "snapshot"}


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


OWNER = {"Authorization": "Bearer t0k"}


def test_app_buttons_and_snapshots_api(core, monkeypatch):
    api, client = core
    monkeypatch.setattr(camvoice.hichip, "HiChip", FakeCtl)
    assert client.post("/cameras/do", json={"action": "left"}).status_code == 401
    assert client.post("/cameras/do", json={"action": "left"}, headers=OWNER).status_code == 400   # камер нет
    cam = api.cams.save_ip({"name": "Улица", "host": "h", "user": "a", "password": "p"})
    api.recorder.stop(cam.id)
    assert client.post("/cameras/do", json={"action": "right"}, headers=OWNER).json() == {"text": "Повернул камеру вправо."}
    assert api.router.camera is api.camvoice
    d = api.recorder.root / cam.id / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    (d / "20261201-120000.jpg").write_bytes(b"\xff\xd8s")
    assert client.get(f"/recordings/snapshots?camera={cam.id}", headers=OWNER).json() == {"files": ["20261201-120000.jpg"]}
    t = client.post("/recordings/token", headers=OWNER).json()["token"]
    assert client.get(f"/recordings/snapshot/{cam.id}/20261201-120000.jpg?t={t}").content == b"\xff\xd8s"
    assert client.get(f"/recordings/snapshot/{cam.id}/..%2Fc.json?t={t}").status_code == 404
    assert client.get(f"/recordings/snapshots?camera=../..", headers=OWNER).json() == {"files": []}
