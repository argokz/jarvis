"""Камеры: кадры из потока, билеты, включение по первому зрителю, камеры устройств через ядро."""
import asyncio
import importlib

import pytest
from fastapi.testclient import TestClient

from jarvis import cameras
from jarvis.cameras import Cameras, CameraError, PcCamera, RtspCamera, parse_ip_cameras, split_jpegs

J1, J2 = b"\xff\xd8one\xff\xd9", b"\xff\xd8two\xff\xd9"


def test_jpegs_are_cut_out_of_a_byte_stream():
    buf = bytearray(b"junk" + J1 + J2[:4])
    assert split_jpegs(buf) == [J1] and bytes(buf) == J2[:4]
    buf += J2[4:]
    assert split_jpegs(buf) == [J2] and not buf
    assert split_jpegs(bytearray(b"no frames")) == []


class FakePc(PcCamera):
    def __init__(self):
        super().__init__(device="/dev/null")
        self.push, self.runs = None, []

    async def start(self, push):
        self.push = push
        self.runs.append("start")

    async def stop(self):
        self.runs.append("stop")


def test_pc_camera_is_off_until_allowed_and_runs_only_while_watched(tmp_path, monkeypatch):
    monkeypatch.setattr(cameras, "STOP_GRACE", 0.01)
    events = []

    async def scenario():
        pc = FakePc()
        hub = Cameras(tmp_path / "c.json", pc=pc, events=events.append)
        assert hub.listing()["sources"] == [] and hub.listing()["pc"] == {"present": True, "allowed": False}
        with pytest.raises(CameraError):
            hub.ticket("pc", "владелец")
        hub.allow_pc(True)
        assert Cameras(tmp_path / "c.json", pc=pc).pc_allowed      # запомнено
        src, who = hub.redeem(hub.ticket("pc", "Телефон владельца"))
        with pytest.raises(CameraError, match="устарела"):
            hub.redeem("чужой")
        gen = hub.watch(src, who)
        first = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0)
        assert pc.runs == ["start"] and hub.listing()["sources"][0]["watching"] == ["Телефон владельца"]
        pc.push(J1)
        assert await first == J1
        await gen.aclose()
        await asyncio.sleep(0.05)
        assert pc.runs == ["start", "stop"]
        assert events[0]["watching"] == ["Телефон владельца"] and events[-1]["watching"] == []
        hub.allow_pc(False)
        assert hub.listing()["sources"] == []

    asyncio.run(scenario())


def test_device_camera_hears_who_watches_and_keeps_viewers_on_reconnect(tmp_path):
    async def scenario():
        hub = Cameras(tmp_path / "c.json")
        told = []

        async def tell(names):
            told.append(names)

        src = hub.register("tab-1", "Планшет", tell)
        with pytest.raises(CameraError):
            hub.register("!!!", "x", tell)
        gen = hub.watch(*hub.redeem(hub.ticket(src.id, "владелец")))
        nxt = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0)
        assert told == [["владелец"]]
        again = hub.register("tab-1", "Планшет", tell)         # переподключился
        again.push(J2)
        assert await nxt == J2
        assert hub.stop_watching(again.id)
        with pytest.raises(StopAsyncIteration):
            await gen.__anext__()
        hub.unregister(again)
        assert hub.listing()["sources"] == []

    asyncio.run(scenario())


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_SIMPLE_TOKEN", "")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        yield api, client


OWNER = {"Authorization": "Bearer t0k"}


def test_owner_watches_a_device_camera_through_the_core(core):
    api, client = core
    assert client.get("/cameras").status_code == 401
    with client.websocket_connect("/cameras/ws?token=t0k") as cam:
        cam.send_json({"type": "hello", "id": "tablet", "name": "Планшет"})
        assert cam.receive_json() == {"type": "viewers", "names": []}
        listed = client.get("/cameras", headers=OWNER).json()["sources"]
        assert [(s["id"], s["name"], s["kind"]) for s in listed] == [("dev-tablet", "Планшет", "device")]
        assert client.post("/cameras/ticket", json={"source": "nope"}, headers=OWNER).status_code == 404
        url = client.post("/cameras/ticket", json={"source": "dev-tablet"}, headers=OWNER).json()["url"]
        assert "t0k" not in url
        src = api.cams.sources["dev-tablet"]

        async def read_one():
            gen = api.cams.watch(*api.cams.redeem(url.split("ticket=")[1]))
            task = asyncio.ensure_future(gen.__anext__())
            await asyncio.sleep(0)
            src.push(J1)
            frame = await task
            await gen.aclose()
            return frame

        assert asyncio.run(read_one()) == J1
        assert client.get(url).status_code == 403                 # билет одноразовый


def test_cameras_are_for_the_owner_only(core):
    api, client = core
    code = client.post("/access/invite", json={"name": "Маша", "role": "resident"}, headers=OWNER).json()["code"]
    masha = client.post("/access/redeem", json={"code": code}).json()["token"]
    assert client.get("/cameras", headers={"Authorization": f"Bearer {masha}"}).status_code == 403
    with pytest.raises(Exception):
        with client.websocket_connect(f"/cameras/ws?token={masha}") as ws:
            ws.receive_json()
    assert client.post("/cameras/pc", json={"allow": True}, headers=OWNER).json()["pc"]["allowed"] is True


def test_ip_cameras_from_settings_and_ffmpeg_args():
    assert parse_ip_cameras("Улица=rtsp://u:p@192.168.0.93:554/11; Плохая=http://x; =rtsp://y\nДвор=rtsps://h/12") == {
        "Улица": "rtsp://u:p@192.168.0.93:554/11", "Двор": "rtsps://h/12"}
    args = RtspCamera("rtsp://u:p@h/11").args()
    assert args[:2] == ["ffmpeg", "-loglevel"] and "tcp" in args and args[-3:] == ["-f", "mjpeg", "-"]
    assert "fps=10,scale='min(1280,iw)':-2" in args


class FakeFeed:
    def __init__(self):
        self.runs, self.push = [], None

    async def start(self, push):
        self.runs.append("start")
        self.push = push

    async def stop(self):
        self.runs.append("stop")


def test_ip_camera_runs_only_while_watched_and_gives_the_assistant_a_fresh_frame(tmp_path, monkeypatch):
    monkeypatch.setattr(cameras, "STOP_GRACE", 0.01)

    async def scenario():
        hub = Cameras(tmp_path / "c.json", ip={"Улица": "rtsp://u:p@h/11"})
        feed = FakeFeed()
        hub.sources["ip-1"].feed = feed
        assert [(s["id"], s["name"], s["kind"]) for s in hub.listing()["sources"]] == [("ip-1", "Улица", "ip")]
        assert hub.find("").id == "ip-1" and hub.find("улиц").id == "ip-1"
        with pytest.raises(CameraError, match="нет камеры"):
            hub.find("гараж")

        async def frames():
            while not feed.push:
                await asyncio.sleep(0)
            for f in (J1, J2, J1):
                feed.push(f)
                await asyncio.sleep(0)

        pusher = asyncio.ensure_future(frames())
        src, frame = await hub.snapshot("Улица", timeout=2)
        await pusher
        assert src.name == "Улица" and frame in (J1, J2)
        await asyncio.sleep(0.05)
        assert feed.runs == ["start", "stop"]                  # кадр взяли — камера погасла

        feed.push = None
        with pytest.raises(CameraError, match="не прислала"):
            await hub.snapshot("Улица", timeout=0.05)

    asyncio.run(scenario())


def test_assistant_gets_the_camera_tool():
    from jarvis.agent import camera_tools
    assert [t.name for t in camera_tools(object())] == ["camera_look"]


def test_ip_camera_added_in_the_app_keeps_its_password_inside(tmp_path):
    from jarvis.cameras import IpCamera, rtsp_error
    hub = Cameras(tmp_path / "c.json")
    cam = hub.save_ip({"name": " Двор ", "host": "192.168.0.93", "port": 554, "path": "11", "user": "admin",
                       "password": "p@ss:w/rd"})
    assert cam.url == "rtsp://admin:p%40ss%3Aw%2Frd@192.168.0.93:554/11"
    pub = hub.listing()["ip"][0]
    assert pub == {"id": cam.id, "name": "Двор", "host": "192.168.0.93", "port": 554, "path": "/11", "user": "admin",
                   "password_set": True}
    assert "p@ss" not in str(hub.listing())
    assert [s["kind"] for s in hub.listing()["sources"]] == ["ip"]
    assert oct((tmp_path / "c.json").stat().st_mode & 0o777) == "0o600"
    # правка без пароля — пароль прежний; после перезапуска ядра всё на месте
    hub.save_ip({"id": cam.id, "name": "Двор", "host": "192.168.0.93", "path": "/12", "user": "admin", "password": ""})
    again = Cameras(tmp_path / "c.json")
    assert again.ip[cam.id].password == "p@ss:w/rd" and again.ip[cam.id].path == "/12"
    assert again.test_url({"id": cam.id, "name": "x", "host": "192.168.0.93", "user": "admin"}).startswith(
        "rtsp://admin:p%40ss")
    assert again.remove_ip(cam.id) and not again.remove_ip(cam.id)
    assert again.listing()["sources"] == [] and Cameras(tmp_path / "c.json").ip == {}
    for bad, why in [({"name": "", "host": "h"}, "назовите"), ({"name": "x", "host": "a b"}, "адрес"),
                     ({"name": "x", "host": "h", "port": 70000}, "порт"), ({"name": "x", "host": "h", "path": "/a b"}, "путь")]:
        with pytest.raises(CameraError, match=why):
            IpCamera.clean(bad)
    assert "логин" in rtsp_error("method DESCRIBE failed: 401 Unauthorized")
    assert "путь" in rtsp_error("404 Stream Not Found")
    assert "не отвечает" in rtsp_error("Connection timed out")


def test_ip_camera_api_is_for_the_owner(core, monkeypatch):
    api, client = core

    async def fake_probe(url, spawn=None, timeout=15.0):
        if "wrong" in url:
            raise CameraError("камера не приняла логин или пароль")
        return J1

    monkeypatch.setattr(api.cameras_mod, "probe", fake_probe)
    body = {"name": "Двор", "host": "192.168.0.93", "user": "admin", "password": "secret"}
    assert client.post("/cameras/ip/test", json=body).status_code == 401
    assert client.post("/cameras/ip/test", json=body, headers=OWNER).json()["preview"].startswith("data:image/jpeg;base64,")
    bad = client.post("/cameras/ip/test", json={**body, "password": "wrong"}, headers=OWNER)
    assert bad.status_code == 400 and "логин" in bad.json()["detail"]
    saved = client.post("/cameras/ip", json=body, headers=OWNER).json()
    assert "secret" not in str(saved) and saved["ip"][0]["password_set"] is True
    cid = saved["ip"][0]["id"]
    assert [s["id"] for s in client.get("/cameras", headers=OWNER).json()["sources"]] == [cid]
    assert client.delete(f"/cameras/ip/{cid}", headers=OWNER).json()["ip"] == []
    assert client.delete(f"/cameras/ip/{cid}", headers=OWNER).status_code == 404
