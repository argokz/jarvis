"""Кто на камерах: справочник по фото, узнавание, сторож с уведомлениями, датчик присутствия, API."""
import asyncio
import base64
import importlib

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from jarvis import people as people_mod
from jarvis.people import People, decode_image, identify
from jarvis.recorder import Event, Recorder
from jarvis.sentry import Sentry
from jarvis.vision import Found, summary


def jpeg(w=800, h=600, color=(40, 120, 200)) -> bytes:
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = color
    return cv2.imencode(".jpg", img)[1].tobytes()


def test_people_with_photos_are_kept_private_and_shrunk(tmp_path):
    ppl = People(tmp_path / "people")
    mama = ppl.add("Мама", "person")
    lucky = ppl.add(" Лаки ", "cat", notify=False)
    with pytest.raises(ValueError, match="уже есть"):
        ppl.add("мама", "person")
    with pytest.raises(ValueError, match="кто это"):
        ppl.add("Кеша", "parrot")
    ppl.add_photo(mama.id, jpeg(2000, 1500))
    stored = tmp_path / "people" / mama.id / mama.photos[0]
    img = cv2.imdecode(np.frombuffer(stored.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert max(img.shape[:2]) == 512 and oct(stored.stat().st_mode & 0o777) == "0o600"
    assert People(tmp_path / "people").items[lucky.id].name == "Лаки"
    assert ppl.photo(mama.id, "../index.json") is None and ppl.photo(mama.id, mama.photos[0]) == stored
    with pytest.raises(ValueError, match="JPEG или PNG"):
        decode_image("data:text/plain;base64," + base64.b64encode(b"hello").decode())
    assert decode_image("data:image/jpeg;base64," + base64.b64encode(jpeg()).decode()).startswith(b"\xff\xd8")
    assert [p.name for p, _ in ppl.refs("person")] == ["Мама"] and ppl.refs("cat") == []
    assert ppl.remove(mama.id) and not stored.exists()


def test_identify_asks_once_and_trusts_only_known_names(tmp_path):
    ppl = People(tmp_path / "people")
    mama = ppl.add("Мама", "person")
    ppl.add_photo(mama.id, jpeg())
    seen = []

    async def ask(content):
        seen.append(content)
        return 'Вот: [{"n": 1, "who": "мама"}, {"n": 2, "who": "Тётя Валя"}, {"n": 3, "who": null}]'

    got = asyncio.run(identify(ppl, [("person", jpeg()), ("person", jpeg()), ("person", jpeg())], ask))
    assert got == ["Мама", None, None] and len(seen) == 1
    assert sum(1 for c in seen[0] if c["type"] == "image") == 4                    # эталон + 3 фрагмента
    assert asyncio.run(identify(ppl, [("cat", jpeg())], ask)) == [None] and len(seen) == 1   # котов не знаем — не спрашиваем


class FakeVision:
    available = True

    def __init__(self, found):
        self.found = found

    async def detect(self, jpg):
        return self.found


def make(tmp_path, found, answer='[{"n": 1, "who": "Мама"}]'):
    ppl = People(tmp_path / "people")
    mama = ppl.add("Мама", "person")
    ppl.add_photo(mama.id, jpeg())
    rec = Recorder(tmp_path / "rec")
    rec.configure({"cam": ("Улица", "u", "s")})
    sent, events = [], []
    now = [1000.0]

    async def ask(content):
        return answer

    async def send(text):
        sent.append(text)

    s = Sentry(FakeVision(found), ppl, rec, None, ask, send, events.append, tmp_path / "sentry.json",
               clock=lambda: now[0])
    return s, rec, sent, events, now


def test_known_person_is_named_on_the_event_and_notified_once_per_ten_minutes(tmp_path):
    found = [Found("person", "человек", 0.9, (10, 10, 100, 300)), Found("car", "машина", 0.8, (300, 300, 200, 100))]
    s, rec, sent, events, now = make(tmp_path, found)
    ev = Event("e1", "cam", 1000, 1005, 0.1, thumb=True)
    rec.cams["cam"].events.append(ev)
    assert asyncio.run(s.check(rec.cams["cam"], ev, jpeg())) == ["Мама"]
    assert ev.labels == ["человек", "машина"] and ev.who == ["Мама"]
    assert Recorder._load_events(tmp_path / "rec" / "cam")[0].who == ["Мама"]           # подпись сохранена
    assert sent == ["📹 Улица: Мама"] and events[-1]["type"] == "camera_detect"
    asyncio.run(s.check(rec.cams["cam"], ev, jpeg()))
    assert len(sent) == 1                                                                # через минуту — молчим
    now[0] += 601
    asyncio.run(s.check(rec.cams["cam"], ev, jpeg()))
    assert len(sent) == 2


def test_strangers_and_animals_are_reported_but_vehicles_and_muted_names_are_not(tmp_path):
    found = [Found("person", "человек", 0.9, (0, 0, 50, 50)), Found("cat", "кошка", 0.7, (0, 0, 20, 20)),
             Found("bus", "автобус", 0.8, (0, 0, 400, 300))]
    s, rec, sent, _, _ = make(tmp_path, found, answer="[]")
    asyncio.run(s.check(rec.cams["cam"], None, jpeg()))
    assert sent == ["📹 Улица: незнакомый человек, кошка"]
    s2, rec2, sent2, _, _ = make(tmp_path / "b", [Found("bus", "автобус", 0.8, (0, 0, 9, 9))])
    asyncio.run(s2.check(rec2.cams["cam"], None, jpeg()))
    assert sent2 == []
    s.configure({"notify_unknown": False, "notify_animals": False})
    s._last.clear()
    asyncio.run(s.check(rec.cams["cam"], None, jpeg()))
    assert len(sent) == 1
    assert summary([Found("person", "человек", 1, (0, 0, 1, 1))] * 3) == ["3 человека"]


def test_presence_sensor_takes_a_frame_from_linked_cameras(tmp_path):
    s, rec, sent, _, _ = make(tmp_path, [Found("person", "человек", 0.9, (0, 0, 50, 50))])
    shots = []

    class Cams:
        async def snapshot(self, cid, who="", timeout=10):
            shots.append((cid, who))
            return type("S", (), {"name": "Улица"})(), jpeg()

    s.cams = Cams()
    s.configure({"presence": {"binary_sensor.room": ["cam"], "light.x": ["cam"]}})
    assert list(s.presence) == ["binary_sensor.room"]

    async def scenario():
        s.on_state("binary_sensor.room", {"state": "off"})
        s.on_state("binary_sensor.room", {"state": "on"})
        s.on_state("binary_sensor.room", {"state": "on"})            # не изменилось — второй раз не смотрим
        s.on_state("binary_sensor.other", {"state": "on"})
        for _ in range(20):
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert shots == [("cam", "датчик присутствия")]
    ev = rec.cams["cam"].events[-1]
    assert ev.reason == "датчик присутствия" and ev.who == ["Мама"] and ev.thumb
    assert sent == ["📹 Улица: Мама"]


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


def test_people_api(core):
    api, client = core
    assert client.get("/people").status_code == 401
    pid = client.post("/people", json={"name": "Смоки", "kind": "cat"}, headers=OWNER).json()["people"][0]["id"]
    data = "data:image/jpeg;base64," + base64.b64encode(jpeg()).decode()
    got = client.post(f"/people/{pid}/photo", json={"data": data}, headers=OWNER).json()["people"][0]
    assert len(got["photos"]) == 1
    assert client.post(f"/people/{pid}/photo", json={"data": "aGVsbG8="}, headers=OWNER).status_code == 400
    t = client.post("/recordings/token", headers=OWNER).json()["token"]
    assert client.get(f"/people/{pid}/photo/{got['photos'][0]}?t={t}").content.startswith(b"\xff\xd8")
    assert client.get(f"/people/{pid}/photo/{got['photos'][0]}").status_code == 403
    assert client.patch(f"/people/{pid}", json={"notify": False}, headers=OWNER).json()["people"][0]["notify"] is False
    assert client.post("/sentry", json={"notify_animals": False}, headers=OWNER).json()["notify_animals"] is False
    assert client.get("/sentry/sensors", headers=OWNER).json() == {"sensors": []}            # без Home Assistant
    assert client.delete(f"/people/{pid}", headers=OWNER).json() == {"people": []}
    assert api.recorder.on_event == api.sentry.on_event and api.sentry.on_state in api.panel.state_hooks
    assert people_mod.KINDS["cat"] == "кошка"


def test_parked_vans_stop_being_events_but_people_never_do(tmp_path):
    vans = [Found("bus", "автобус", 0.8, (0, 100, 200, 260)), Found("bus", "автобус", 0.8, (380, 110, 260, 250))]
    s, rec, _, _, now = make(tmp_path, vans, answer="[]")
    cam = rec.cams["cam"]
    for i in range(4):
        ev = Event(f"e{i}", "cam", now[0], now[0], 0.1, thumb=True)
        cam.events.append(ev)
        asyncio.run(s.check(cam, ev, jpeg()))
        now[0] += 60
    assert cam.events[0].labels == ["автобус ×2"] and cam.events[-1].labels == []    # стоят — не событие
    s.vision.found = vans + [Found("person", "человек", 0.9, (250, 100, 60, 200))]
    ev = Event("e9", "cam", now[0], now[0], 0.1, thumb=True)
    cam.events.append(ev)
    asyncio.run(s.check(cam, ev, jpeg()))
    assert ev.labels == ["человек"]
    assert [x["id"] for x in s.strangers()] == ["e9"] and s.stranger_file("e9_cam.jpg")   # незнакомец сохранён


def test_scan_takes_more_frames_until_someone_appears(tmp_path, monkeypatch):
    import jarvis.recorder as recorder_mod
    monkeypatch.setattr(recorder_mod, "SCAN_EVERY", 0)
    s, rec, sent, _, now = make(tmp_path, [], answer="[]")
    cam = rec.cams["cam"]
    (cam.dir / "events").mkdir(parents=True, exist_ok=True)
    shots = [jpeg(), jpeg(color=(1, 2, 3))]

    async def probe(url):
        if len(shots) == 1:
            s.vision.found = [Found("person", "человек", 0.9, (0, 0, 50, 50))]
        return shots.pop(0)

    rec._probe = probe
    rec.on_scan = s.scan
    ev = Event("e1", "cam", now[0], now[0], 0.1, thumb=True)
    cam.events.append(ev)
    asyncio.run(rec._scan(cam, ev))
    assert ev.labels == ["человек"] and shots == [] and sent == ["📹 Улица: незнакомый человек"]
