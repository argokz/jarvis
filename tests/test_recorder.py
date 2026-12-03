"""Записи камер: детектор движения, фрагменты, место на диске, события, сводка, управление HiChip, API."""
import subprocess
import shutil
import asyncio
import importlib
import os
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis import hichip, recorder
from jarvis.recorder import FRAME, Detector, Event, Recorder, Summary, motion_share, pick, segment_start

STILL = bytes([100]) * FRAME


def moved(share: float, base: bytes = STILL) -> bytes:
    """Кадр, где изменилась доля share пикселей (детектор смотрит каждый второй)."""
    n = int(FRAME * share)
    return bytes([200]) * n + base[n:]


def test_motion_share_counts_changed_pixels():
    assert motion_share(b"", STILL) == 0.0
    assert motion_share(STILL, STILL) == 0.0
    assert abs(motion_share(STILL, moved(0.1)) - 0.1) < 0.01


def test_detector_opens_on_steady_motion_closes_after_quiet_and_ignores_light_switch():
    d = Detector()
    assert d.feed(STILL, 0) is None
    assert d.feed(moved(0.05), 0.5) is None                       # один кадр — ещё не событие
    hit = d.feed(STILL, 1.0)                                       # снова изменение относительно прошлого кадра
    assert hit == ("start", 1.0, pytest.approx(0.05, abs=0.01))
    assert d.feed(STILL, 2.0) is None
    assert d.feed(STILL, 9.5) == ("end", 1.0, pytest.approx(0.05, abs=0.01))
    d2 = Detector()
    d2.feed(STILL, 0)
    for t in (0.5, 1.0, 1.5):                                       # ИК-подсветка: изменилось почти всё
        assert d2.feed(moved(0.9) if t != 1.0 else STILL, t) is None


def touch(path, size=10, mtime=None):
    path.write_bytes(b"x" * size)
    if mtime:
        os.utime(path, (mtime, mtime))


def ts(s: str) -> float:
    return datetime.strptime(s, "%Y%m%d-%H%M%S").timestamp()


def test_segments_events_and_disk_limit(tmp_path):
    rec = Recorder(tmp_path, cap_bytes=25)
    rec.configure({"cam": ("Улица", "rtsp://a/12", "rtsp://a/11")})
    d = tmp_path / "cam"
    for name in ("20261201-100000", "20261201-101000", "20261201-102000"):
        touch(d / f"{name}.mp4", 10, ts(name) + 600)
    (d / "junk.mp4").write_bytes(b"x")
    segs = rec.segments("cam")
    assert [s["file"] for s in segs] == ["20261201-100000.mp4", "20261201-101000.mp4", "20261201-102000.mp4"]
    assert segs[0]["end"] == ts("20261201-101000") and segment_start(d / "junk.mp4") is None
    assert rec.file("cam", "../etc/passwd") is None and rec.file("cam", "20261201-100000.mp4")
    old = Event("e1", "cam", ts("20261201-100100"), ts("20261201-100110"), 0.1, thumb=True)
    new = Event("e2", "cam", ts("20261201-102100"), ts("20261201-102110"), 0.2)
    rec.cams["cam"].events = [old, new]
    (d / "events" / "e1.jpg").write_bytes(b"\xff\xd8")
    rec._append(rec.cams["cam"], old)
    rec._append(rec.cams["cam"], new)
    rec.note("cam", "e2", "курьер у калитки")
    assert Recorder._load_events(d)[1].note == "курьер у калитки"   # заметка пережила перезапуск
    assert rec.clean() == 1                       # 30 байт > 25: удаляем старое, пока не станет ≤ 90% лимита
    assert sorted(p.name for p in d.glob("*.mp4") if segment_start(p)) == ["20261201-101000.mp4", "20261201-102000.mp4"]
    assert [e.id for e in rec.cams["cam"].events] == ["e2"] and not (d / "events" / "e1.jpg").exists()
    assert [e.id for e in Recorder._load_events(d)] == ["e2"]


def test_summary_picks_spread_events_and_asks_once_per_camera(tmp_path):
    evs = [Event(f"e{i}", "cam", 1000 + i, 1001 + i, i / 100, thumb=True) for i in range(30)]
    chosen = pick(evs, 6)
    assert len(chosen) == 6 and chosen == sorted(chosen, key=lambda e: e.start)
    rec = Recorder(tmp_path)
    rec.configure({"cam": ("Улица", "u", "s"), "two": ("Двор", "u2", "s2")})
    rec.cams["cam"].events = evs[:3]
    for e in evs[:3]:
        (tmp_path / "cam" / "events" / f"{e.id}.jpg").write_bytes(b"\xff\xd8jpg")
    asked, sent = [], []

    async def ask(prompt, images):
        asked.append((prompt, images))
        return "Приходил курьер."

    async def send(text):
        sent.append(text)

    s = Summary(rec, ask, send, at_fn=lambda: "08:00", clock=lambda: 1000 + 3600)
    text = asyncio.run(s.build())
    assert "Улица: событий движения — 3\nПриходил курьер." in text and "Двор: движения за сутки не было" in text
    assert len(asked) == 1 and len(asked[0][1]) == 3 and "Улица" in asked[0][0]
    morning = datetime(2026, 12, 2, 8, 5).timestamp()
    s2 = Summary(rec, ask, send, at_fn=lambda: "08:00", clock=lambda: morning)
    asyncio.run(s2.tick())
    asyncio.run(s2.tick())
    assert len(sent) == 1                                            # раз в сутки
    assert asyncio.run(Summary(rec, ask, send, at_fn=lambda: "",
                               clock=lambda: morning).tick()) is None


def test_recording_args_write_fragmented_mp4_and_gray_frames(tmp_path):
    rec = Recorder(tmp_path)
    rec.configure({"cam": ("Улица", "rtsp://u:p@h/12", "rtsp://u:p@h/11")})
    a = rec.args(rec.cams["cam"])
    assert "-c:v" in a and a[a.index("-c:v") + 1] == "copy"
    assert any("frag_keyframe" in x for x in a) and str(tmp_path / "cam" / "%Y%m%d-%H%M%S.mp4") in a
    assert "fps=2,scale=160:90,format=gray" in a and a[-1] == "-"
    rec.configure({})                                                  # камеру убрали — запись остановлена
    assert rec.cams == {}


def test_recorder_runs_ffmpeg_detects_motion_and_snaps_a_frame(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "QUIET_SEC", 0.0)
    frames = [STILL, moved(0.05), STILL, STILL, STILL]

    class Proc:
        returncode = None

        def terminate(self):
            self.returncode = -15

        def __init__(self):
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(b"".join(frames))
            self.stdout.feed_eof()

    async def spawn(*args, **kw):
        return Proc()

    async def probe(url):
        assert url.endswith("/11")
        return b"\xff\xd8snap"

    seen = []
    t = iter(range(100))

    async def scenario():
        rec = Recorder(tmp_path, spawn=spawn, probe=probe, notify=seen.append, clock=lambda: float(next(t)))
        rec.configure({"cam": ("Улица", "rtsp://h/12", "rtsp://h/11")})
        for _ in range(50):
            await asyncio.sleep(0.01)
            if rec.cams["cam"].events and rec.cams["cam"].events[0].thumb:
                break
        rec.stop("cam")
        return rec

    rec = asyncio.run(scenario())
    ev = Recorder._load_events(tmp_path / "cam")
    assert len(ev) == 1 and ev[0].end >= ev[0].start
    assert (tmp_path / "cam" / "events" / f"{ev[0].id}.jpg").read_bytes() == b"\xff\xd8snap"
    assert seen and seen[0]["type"] == "camera_motion" and seen[0]["name"] == "Улица"
    assert rec.cams == {}


def test_hichip_control_reads_and_sets_through_cgi():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        cmd = req.url.params.get("cmd", "")
        if req.headers.get("authorization", "") != httpx.BasicAuth("admin", "pw")._auth_header:
            return httpx.Response(401)
        if cmd == "getimageattr":
            return httpx.Response(200, text='var brightness="120"; var flip="on"; var mirror="off";')
        if cmd == "getaudioflag":
            return httpx.Response(200, text='var audioflag="1";')
        if cmd == "getinfrared":
            return httpx.Response(200, text='var infraredstat="auto";')
        if req.url.path.endswith(("sysreboot.cgi", "ptzctrl.cgi", "preset.cgi")) or cmd.startswith("set"):
            return httpx.Response(200, text="[Succeed]set ok.")
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cam = hichip.HiChip("192.168.0.93", "admin", "pw", client=client)
    assert asyncio.run(cam.state()) == {"audio": True, "infrared": "auto", "flip": True, "mirror": False,
                                        "brightness": 120}
    asyncio.run(cam.set("infrared", "close"))
    assert "-infraredstat=close" in calls[-4]
    asyncio.run(cam.set("brightness", 999))
    assert "-brightness=255" in calls[-4]
    asyncio.run(cam.set("audio", False))
    assert "cmd=setaudioflag" in calls[-4] and "-audioflag=0" in calls[-4]
    assert asyncio.run(cam.set("reboot", None)) == {"rebooting": True}
    assert asyncio.run(cam.set("move", "left")) == {"moved": "left"}
    assert "ptzctrl.cgi" in calls[-1] and "-step=1" in calls[-1] and "-act=left" in calls[-1]
    asyncio.run(cam.set("move_hold", "up"))
    assert "-step=0" in calls[-1] and "-act=up" in calls[-1]
    asyncio.run(cam.set("move", "stop"))
    assert "-act=stop" in calls[-1]
    asyncio.run(cam.set("preset_goto", 3))
    assert "preset.cgi" in calls[-1] and "-act=goto" in calls[-1] and "-number=2" in calls[-1]
    with pytest.raises(hichip.CameraControlError, match="повернуть"):
        asyncio.run(cam.set("move", "spin"))
    with pytest.raises(hichip.CameraControlError, match="от 1 до 8"):
        asyncio.run(cam.set("preset_set", 9))
    with pytest.raises(hichip.CameraControlError, match="ночной"):
        asyncio.run(cam.set("infrared", "disco"))
    bad = hichip.HiChip("h", "admin", "wrong", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(hichip.CameraControlError, match="логин"):
        asyncio.run(bad.state())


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


def test_recordings_api_lists_plays_with_a_short_key_and_hides_from_others(core):
    api, client = core
    api.recorder.configure({"cam": ("Улица", "rtsp://h/12", "rtsp://h/11")})
    api.recorder.stop("cam")
    api.recorder.configure({"cam": ("Улица", "rtsp://h/12", "rtsp://h/11")})
    d = api.recorder.root / "cam"
    today = datetime.now().strftime("%Y%m%d")
    name = f"{today}-000000.mp4"
    (d / name).write_bytes(b"0123456789" * 10)
    ev = Event("e1", "cam", datetime.now().timestamp(), datetime.now().timestamp() + 5, 0.1, thumb=True)
    api.recorder.cams["cam"].events = [ev]
    (d / "events" / "e1.jpg").write_bytes(b"\xff\xd8jpg")
    assert client.get("/recordings").status_code == 401
    got = client.get("/recordings", headers=OWNER).json()
    assert got["camera"] == "cam" and got["segments"][0]["file"] == name and got["events"][0]["id"] == "e1"
    assert client.get(f"/recordings/media/cam/{name}").status_code == 403
    t = client.post("/recordings/token", headers=OWNER).json()["token"]
    part = client.get(f"/recordings/media/cam/{name}?t={t}", headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == b"0123456789"      # перемотка в плеере
    assert client.get(f"/recordings/thumb/e1?t={t}").content == b"\xff\xd8jpg"
    assert client.get(f"/recordings/media/cam/..%2Fj.db?t={t}").status_code == 404
    assert client.get("/cameras/ip/nope/control", headers=OWNER).status_code == 404
    api.recorder.stop("cam")


def test_turning_the_camera_is_not_motion(tmp_path):
    now = [100.0]
    rec = Recorder(tmp_path, clock=lambda: now[0])
    rec.configure({"cam": ("Улица", "u", "s")})
    rec.mute("cam", 8)
    assert rec.cams["cam"].mute_until == 108.0
    rec.mute("нет такой")


def test_device_camera_frames_are_encoded_and_the_last_frame_is_the_event_picture(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "QUIET_SEC", 0.0)
    written = bytearray()

    grays = iter([[STILL, moved(0.05)], [STILL, STILL]])

    class Stdin:
        def write(self, b):
            written.extend(b)
            proc.stdout.feed_data(b"".join(next(grays, [])))   # ffmpeg отдаёт кадры детектору после JPEG

        async def drain(self):
            pass

        def close(self):
            proc.stdout.feed_eof()

    class Proc:
        returncode = None

        def __init__(self):
            self.stdin = Stdin()
            self.stdout = asyncio.StreamReader()

        def terminate(self):
            self.returncode = -15

    proc = None

    async def spawn(*args, **kw):
        nonlocal proc
        assert "-" in args and "mjpeg" in args and "libx264" in args
        proc = Proc()
        return proc

    async def frames():
        for f in (b"\xff\xd8a\xff\xd9", b"\xff\xd8b\xff\xd9"):
            yield f
            await asyncio.sleep(0)

    t = iter(range(100))

    async def scenario():
        rec = Recorder(tmp_path, spawn=spawn, clock=lambda: float(next(t)))
        rec.configure_frames({"dev-tab": ("Планшет", frames)})
        for _ in range(50):
            await asyncio.sleep(0.01)
            if Recorder._load_events(tmp_path / "dev-tab"):
                break
        rec.configure({})                        # настройка IP-камер не трогает камеры устройств
        assert "dev-tab" in rec.cams
        rec.configure_frames({})
        return rec

    rec = asyncio.run(scenario())
    assert bytes(written).startswith(b"\xff\xd8a")
    ev = Recorder._load_events(tmp_path / "dev-tab")
    assert len(ev) == 1 and (tmp_path / "dev-tab" / "events" / f"{ev[0].id}.jpg").read_bytes().startswith(b"\xff\xd8")
    assert rec.cams == {}


def test_device_recordings_are_kept_for_a_day(tmp_path):
    now = ts("20261202-120000")
    rec = Recorder(tmp_path, clock=lambda: now)
    rec.configure_frames({"dev-tab": ("Планшет", lambda: None)}, keep_sec=86400)
    d = tmp_path / "dev-tab"
    for name in ("20261201-110000", "20261201-130000"):
        touch(d / f"{name}.mp4", 10)
    assert rec.clean() == 1
    assert [p.name for p in d.glob("*.mp4")] == ["20261201-130000.mp4"]


def test_record_switch_is_only_for_pc_and_devices(tmp_path):
    from jarvis.cameras import Cameras, CameraError
    hub = Cameras(tmp_path / "c.json")
    hub.set_record("dev-abc", True)
    hub.set_record("pc", True)
    assert Cameras(tmp_path / "c.json").record == {"dev-abc", "pc"}
    assert hub.record_names() == {"dev-abc": "Устройство", "pc": "Вебкамера компьютера"}
    with pytest.raises(CameraError):
        hub.set_record("ipc-1", True)
    hub.set_record("pc", False)
    assert hub.listing()["record"] == ["dev-abc"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="нет ffmpeg")
def test_recordings_are_served_as_plain_mp4_that_starts_at_once(tmp_path):
    rec = Recorder(tmp_path)
    rec.configure({"cam": ("Улица", "u", "s")})
    name = "20261202-220758.mp4"
    src = tmp_path / "cam" / name
    src.parent.mkdir(parents=True, exist_ok=True)
    # как пишет запись камер: фрагментами, чтобы файл читался ещё во время записи
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=5", "-t", "2",
                    "-c:v", "libx264", "-movflags", "+frag_keyframe+empty_moov", str(src)], check=True)
    out = asyncio.run(rec.playable("cam", name))
    assert out == tmp_path / "cam" / ".play" / name and out.read_bytes().find(b"moof") < 0     # без фрагментов
    assert asyncio.run(rec.playable("cam", name)) == out                                     # второй раз — из готового
    assert asyncio.run(rec.playable("cam", "../x.mp4")) is None
