"""Волна 3: умные кнопки Telegram, сторож звонков, сессии вкладок, комната голосового клиента."""
import asyncio
import json
from types import SimpleNamespace as NS

import httpx

from jarvis import callwatch, tgsmart
from jarvis.router import stamp
from jarvis.workstation import Workstation

# --- умные кнопки Telegram ------------------------------------------------------------------


def test_detect_music_after_wave_request_and_tools():
    assert tgsmart.detect("Запусти мою волну", "Включаю «Мою волну».")[0] == "music"
    assert tgsmart.detect("сделай что-нибудь", "Готово", ["mcp__jarvis__music_play"]) == ["music"]
    assert tgsmart.detect("включи кинопоиск на телевизоре") == ["tv"]
    assert tgsmart.detect("выключи свет в зале", "", ["HassTurnOff"]) == ["home"]
    assert tgsmart.detect("поставь таймер на 5 минут", "Таймер на 5 минут") == ["plans"]
    assert tgsmart.detect("какая погода?", "Солнечно") == []
    assert len(tgsmart.detect("музыку на телевизоре и свет и таймер")) == 2  # не больше двух пультов


def test_keyboards_fit_telegram_limits():
    kbs = [tgsmart.music_kb(), tgsmart.tv_kb(), tgsmart.pc_kb(), tgsmart.plans_kb(),
           tgsmart.home_kb([{"entity_id": "light." + "x" * 80, "name": "Очень длинное имя лампы", "on": True}] * 15),
           tgsmart.tabs_kb([{"id": 1, "title": "T" * 100}] * 12)]
    for kb in kbs:
        for row in kb:
            assert 1 <= len(row) <= 4
            for text, data in row:
                assert text and data.startswith("x:") and len(data.encode()) <= 64
    music = {d for row in tgsmart.music_kb() for _, d in row}
    assert {"x:m:next", "x:m:previous", "x:m:pause", "x:m:play"} <= music


def test_home_items_keep_only_switchable_devices():
    ov = {"items": [
        {"entity_id": "light.zal", "name": "Люстра", "control": True, "on": False},
        {"entity_id": "switch.tea", "name": "Чайник", "control": True, "on": True},
        {"entity_id": "sensor.t", "name": "Температура", "control": False},
        {"entity_id": "lock.door", "name": "Замок", "control": True, "on": True},
        {"entity_id": "light.off", "name": "Нет связи", "control": True, "available": False},
    ]}
    items = tgsmart.home_items(ov)
    assert [i["entity_id"] for i in items] == ["switch.tea", "light.zal"]  # включённые — первыми


class FakePlayer:
    def __init__(self, active=True):
        self.active, self.state, self.calls = active, "playing", []

    def control(self, action, seconds=None):
        self.calls.append(action)
        return f"плеер: {action}"

    def status(self):
        return "Играет: трек"


class FakeStation:
    def __init__(self, state="playing"):
        self._state, self.calls = state, []

    async def state(self):
        return {"state": self._state, "attributes": {"media_artist": "Artist", "media_title": "Song"}}

    async def control(self, action):
        self.calls.append(action)
        return f"Станция: {action}"


def test_remote_prefers_pc_player_then_station_then_mpris():
    player = FakePlayer()
    station = FakeStation()
    tunes = NS(sources={"youtube": 1}, player=player, station=station, available=True)
    r = tgsmart.Remote(tunes=tunes)
    assert asyncio.run(r.music("next")) == "плеер: next" and player.calls == ["next"]

    player.active = False
    assert asyncio.run(r.music("pause")) == "Станция: pause" and station.calls == ["pause"]
    assert "Artist — Song" in asyncio.run(r.music("status"))

    station._state = "off"
    mpris = []

    async def media(action, seconds=None):
        mpris.append(action)
        return "mpris ok"
    r.computer = NS(media=media)
    assert asyncio.run(r.music("previous")) == "mpris ok" and mpris == ["previous"]


def test_remote_home_toggle_and_stale_index():
    acted = []

    async def act(eid, action, value=None):
        acted.append((eid, action))
        return {"ok": True}

    r = tgsmart.Remote(panel=NS(enabled=True, act=act))
    r.home_cache = [{"entity_id": "light.zal", "name": "Люстра", "on": False},
                    {"entity_id": "climate.ac", "name": "Кондиционер", "on": True}]
    assert asyncio.run(r.home_toggle(0)) == "Люстра: включено"
    assert asyncio.run(r.home_toggle(1)) == "Кондиционер: выключено"
    assert acted == [("light.zal", "toggle"), ("climate.ac", "off")]
    assert "устарел" in asyncio.run(r.home_toggle(7))


def test_station_control_calls_home_assistant_service():
    from jarvis.music import Station

    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, json.loads(req.content or b"{}")))
        return httpx.Response(200, json=[])

    st = Station("http://ha", "tok", "media_player.yandex_station_x",
                 client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert asyncio.run(st.control("next")) == "Станция: следующий трек."
    assert seen == [("POST", "/api/services/media_player/media_next_track",
                     {"entity_id": "media_player.yandex_station_x"})]


# --- сторож звонков -------------------------------------------------------------------------


def test_in_call_detection_ignores_jarvis_and_unknown_apps():
    assert callwatch.in_call({"mic_apps": ["Telegram Desktop"]}) == (True, "Telegram Desktop")
    assert callwatch.in_call({"mic_apps": ["jarvis-voice", "WebKitWebProcess"]}) == (False, "")
    assert callwatch.in_call({"mic_apps": ["audacity"]}) == (False, "")
    assert callwatch.in_call({"mic_apps": [], "camera_busy": True}) == (True, "камера")
    assert callwatch.in_call({"mic_apps": ["audacity"]}, callwatch.parse_apps("audacity")) == (True, "audacity")


def test_call_pauses_and_resumes_only_what_it_paused():
    tele = {"mic_apps": [], "camera_busy": False, "mic_busy": False, "cpu_pct": 5, "ram_pct": 40}
    media = []

    async def telemetry():
        return dict(tele)

    async def players():
        return [{"status": "Playing"}]

    async def m(action, seconds=None):
        media.append(action)
        return "ok"

    computer = NS(telemetry=telemetry, players=players, media=m)
    player = FakePlayer()
    w = callwatch.CallWatch(computer=computer, player=player, pause_fn=lambda: True)
    assert asyncio.run(w.tick())["in_call"] is False
    tele["mic_apps"] = ["zoom"]
    got = asyncio.run(w.tick())
    assert got["in_call"] and set(got["paused"]) == {"player", "pc"}
    assert player.calls == ["pause"] and media == ["pause"]
    asyncio.run(w.tick())  # звонок продолжается — повторно ничего не трогаем
    assert media == ["pause"]
    tele["mic_apps"] = []
    got = asyncio.run(w.tick())
    assert not got["in_call"] and got["paused"] == []
    assert player.calls == ["pause", "play"] and media == ["pause", "play"]


def test_pc_sensors_are_published_to_home_assistant():
    posted = {}

    def handler(req: httpx.Request):
        posted[req.url.path] = json.loads(req.content)
        return httpx.Response(200, json={})

    w = callwatch.CallWatch(hass_url="http://ha", hass_token="t",
                            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    n = asyncio.run(w.publish({"mic_apps": ["telegram"], "mic_busy": True, "camera_busy": False,
                               "cpu_pct": 12.5, "ram_pct": 61}))
    assert n == 5
    assert posted["/api/states/binary_sensor.jarvis_pc_in_call"]["state"] == "on"
    assert posted["/api/states/binary_sensor.jarvis_pc_camera_busy"]["state"] == "off"
    assert posted["/api/states/sensor.jarvis_pc_cpu"]["attributes"]["unit_of_measurement"] == "%"


# --- сессии вкладок и чтение страницы -----------------------------------------------------------


def test_tab_sessions_save_restore_delete(tmp_path):
    ws = Workstation(sessions_file=tmp_path / "s.json", opener=lambda url: None)
    opened = []

    async def list_tabs():
        return {"mode": "basic", "tabs": [
            {"id": "1", "title": "Хабр", "url": "https://habr.com/"},
            {"id": "2", "title": "Настройки", "url": "chrome://settings"},
        ]}

    async def open_tab(url):
        opened.append(url)
        return {"ok": True, "url": url}

    ws.list_tabs, ws.open_tab = list_tabs, open_tab
    saved = asyncio.run(ws.save_tab_session("Работа"))
    assert saved["count"] == 1  # служебные chrome:// не сохраняются
    assert [s["name"] for s in ws.list_tab_sessions()] == ["Работа"]
    assert asyncio.run(ws.restore_tab_session("работа"))["opened"] == 1 and opened == ["https://habr.com/"]
    ws.delete_tab_session("РАБОТА")
    assert ws.list_tab_sessions() == []


def test_html_to_text_strips_scripts_and_markup():
    title, body = Workstation._html_to_text(
        "<html><head><title>Тест &amp; страница</title><script>var x=1</script></head>"
        "<body><h1>Заголовок</h1><p>Первый абзац</p><style>.a{}</style><div>Второй</div></body></html>")
    assert title == "Тест & страница"
    assert "var x" not in body and ".a{}" not in body
    assert body.splitlines() == ["Заголовок", "Первый абзац", "Второй"]


# --- комната голосового клиента -----------------------------------------------------------------


def test_stamp_adds_room_only_when_known():
    assert stamp(0, "включи свет").endswith("] включи свет")
    assert "комната: Кабинет" in stamp(0, "включи свет", "Кабинет")
    assert "комната" not in stamp(0, "включи свет", "  ")


# --- почта read-only (IMAP) и локальный офлайн-фолбэк -------------------------------------------


def test_mail_readonly_parses_utf8_and_never_writes():
    from email.message import EmailMessage
    from jarvis.mail import Mail

    msg = EmailMessage()
    msg["From"] = "Алиса <alice@example.com>"
    msg["Subject"] = "Встреча завтра"
    msg.set_content("Привет! Не забудь про встречу в 10:00.")
    raw = msg.as_bytes()
    readonly_flags = []

    class FakeImap:
        def login(self, u, p):
            return ("OK", [])

        def select(self, folder, readonly=False):
            readonly_flags.append(readonly)
            return ("OK", [b"1"])

        def search(self, charset, criteria):
            return ("OK", [b"1"])

        def fetch(self, num, spec):
            assert "PEEK" in spec
            return ("OK", [(b"1 (BODY[] {100})", raw)])

        def logout(self):
            return ("BYE", [])

    m = Mail("imap.test", "u", "p", connector=lambda *a, **kw: FakeImap())
    out = asyncio.run(m.call({"action": "unread"}))
    assert readonly_flags == [True]
    assert "Встреча завтра" in out and "Не забудь" in out
    brief = asyncio.run(m.brief_unread())
    assert "Непрочитанных писем: 1" in brief and "Встреча завтра" in brief


def test_router_local_fallback_executes_local_tool(tmp_path, monkeypatch):
    from jarvis.config import Settings
    from jarvis.notify import Notifier
    from jarvis.router import VoiceRouter
    from jarvis.store import Store

    s = Settings(vault=tmp_path / "vault", db=tmp_path / "j.db", local_llm_url="http://127.0.0.1:11434/v1",
                 local_llm_model="qwen2.5:7b")
    (tmp_path / "vault" / "10_Projects").mkdir(parents=True)
    store = Store(s.db)
    brain = NS(journal_note=lambda *a, **kw: None)
    called = []

    class FakeTv:
        enabled = True

        async def call(self, args):
            called.append(args)
            return "Телевизор включён."

    router = VoiceRouter(s, brain, store, Notifier("", ""), tv=FakeTv())

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "tv_control", "arguments": '{"action":"power_on"}'},
                        }],
                    }
                }]
            }

    class FakeAsyncClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            assert url == "http://127.0.0.1:11434/v1/chat/completions"
            return FakeResp()

    monkeypatch.setattr("jarvis.router.httpx.AsyncClient", FakeAsyncClient)
    reply = asyncio.run(router._local_fallback(
        "owner", "voice", "sys", [{"role": "user", "content": "включи тв"}],
        [{"name": "tv_control", "description": "tv", "input_schema": {"type": "object"}}],
        {"tv_control"}, set(),
    ))
    assert reply == "Телевизор включён." and called == [{"action": "power_on"}]

