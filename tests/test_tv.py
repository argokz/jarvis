"""Телевизор Android TV (tv.py и вкладка «Дом»): включение без заставки, кнопки пульта, приложения и YouTube."""
import asyncio
import json

import httpx
import pytest

from jarvis import tv
from jarvis.homepanel import Panel, PanelError, item


def make_tv(states=None, on_call=None, entity_id=""):
    calls = []
    default_states = states if states is not None else [
        {"entity_id": "remote.zal_televizor", "state": "unknown", "attributes": {"friendly_name": "ИК ТВ", "supported_features": 0}},
        {"entity_id": "remote.tv", "state": "on", "attributes": {
            "friendly_name": "Xiaomi TV", "supported_features": 7, "current_activity": "com.google.android.youtube.tv",
        }},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        calls.append((req.method, req.url.path, body))
        if on_call:
            got = on_call(req.method, req.url.path, body)
            if got is not None:
                return got
        if req.url.path == "/api/states":
            return httpx.Response(200, json=default_states)
        if req.url.path.startswith("/api/states/"):
            eid = req.url.path.removeprefix("/api/states/")
            found = next((s for s in default_states if s["entity_id"] == eid), None)
            return httpx.Response(200, json=found) if found else httpx.Response(404, text="not found")
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return tv.TV("http://ha.test:8123", "tok", entity_id=entity_id, client=client), calls


def test_app_resolution_and_titles():
    assert tv.app_title("com.google.android.youtube.tv") == "YouTube"
    assert tv.app_title("ru.kinopoisk.tv") == "Кинопоиск"
    assert tv.resolve_app("кинопоиск") == ("Кинопоиск", "https://hd.kinopoisk.ru")
    assert tv.resolve_app("Ютуб") == ("YouTube", "https://www.youtube.com")
    assert tv.resolve_app("https://example.com/live") == ("example.com", "https://example.com/live")
    assert tv.resolve_app("ru.ivi.client") == ("Иви", "ru.ivi.client")
    assert tv.resolve_app("неизвестное приложение со словами") is None


def test_tv_skips_empty_ir_remotes_and_controls_android_tv(monkeypatch):
    t, calls = make_tv()
    assert asyncio.run(t.call({"action": "status"})) == "Xiaomi TV: включён, открыто: YouTube."
    assert asyncio.run(t.call({"action": "power_off"})) == "Выключил телевизор."
    assert calls[-1] == ("POST", "/api/services/remote/turn_off", {"entity_id": "remote.tv"})

    assert asyncio.run(t.call({"action": "key", "key": "vol_down", "repeats": 3})) == "Готово."
    assert calls[-1] == ("POST", "/api/services/remote/send_command", {
        "entity_id": "remote.tv", "command": "VOLUME_DOWN", "num_repeats": 3, "delay_secs": 0.15,
    })

    assert asyncio.run(t.call({"action": "app", "app": "Кинопоиск"})) == "Открыл Кинопоиск на телевизоре."
    assert calls[-1] == ("POST", "/api/services/remote/turn_on", {
        "entity_id": "remote.tv", "activity": "https://hd.kinopoisk.ru",
    })

    async def fake_search(q):
        return "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "Клип (Канал)"

    monkeypatch.setattr(tv, "search_youtube_url", fake_search)
    assert asyncio.run(t.call({"action": "youtube", "query": "клип"})) == "Включил на телевизоре: Клип (Канал)."
    assert calls[-1] == ("POST", "/api/services/remote/turn_on", {
        "entity_id": "remote.tv", "activity": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    })


def test_panel_shows_android_tv_remote_and_hides_ir_stub(monkeypatch):
    ir = item({"entity_id": "remote.zal_tv", "state": "unknown", "attributes": {"supported_features": 0}}, {}, {}, "Зал", False)
    assert ir is None
    smart = item({
        "entity_id": "remote.tv", "state": "on",
        "attributes": {"friendly_name": "Xiaomi TV", "supported_features": 7, "current_activity": "ru.kinopoisk.tv"},
    }, {}, {}, "Зал", True)
    assert smart["tv"] is True and smart["on"] is True and smart["activity"] == "Кинопоиск"

    calls = []
    panel = Panel("http://ha.test:8123", "tok", client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: calls.append((req.url.path, json.loads(req.content))) or httpx.Response(200, json={})),
    ))
    assert asyncio.run(panel.remote_key("remote.tv", "home")) == {"ok": True, "command": "HOME"}
    assert calls[-1] == ("/api/services/remote/send_command", {"entity_id": "remote.tv", "command": "HOME"})
    assert asyncio.run(panel.remote_app("remote.tv", "YouTube"))["activity"] == "https://www.youtube.com"
    with pytest.raises(PanelError):
        asyncio.run(panel.remote_key("light.lamp", "home"))


# --- ADB: приложения по пакету и каналы по номеру --------------------------------------------------

class FakeAdb:
    """Поддельный adb: помнит команды и отвечает по правилам reply(args) → (код, вывод)."""

    def __init__(self, reply=None):
        self.cmds, self.reply = [], reply

    async def __call__(self, *args, **kw):
        self.cmds.append(args)
        if self.reply:
            got = self.reply(args)
            if got is not None:
                return got
        if args[0] == "connect":
            return 0, f"connected to {args[1]}\n"
        return 0, "Events injected: 1\n"

    def shells(self):
        return [a[3:] for a in self.cmds if a[:1] == ("-s",)]


def adb_tv(reply=None, current="com.google.android.tvlauncher"):
    fake = FakeAdb(reply)
    television, calls = make_tv(states=[{"entity_id": "remote.tv", "state": "on", "attributes": {
        "friendly_name": "TV", "supported_features": 4, "current_activity": current}}])
    television.adb = tv.Adb("192.168.0.184", fake)
    return television, calls, fake


async def test_apps_open_by_package_through_adb_not_as_links():
    television, calls, fake = adb_tv()
    assert await television.call({"action": "app", "app": "Кинопоиск"}) == "Открыл Кинопоиск на телевизоре."
    assert fake.cmds[0] == ("connect", "192.168.0.184:5555")
    assert fake.shells() == [("monkey", "-p", "ru.kinopoisk.tv", "-c", "android.intent.category.LEANBACK_LAUNCHER", "1")]
    assert not any(path.endswith("remote/turn_on") for _, path, _ in calls)      # не ссылкой в браузер
    for name, package in (("иви", "ru.ivi.client"), ("лампа", "top.rootu.lampa"), ("Qino", "kz.tele2.tv"),
                          ("каналы", "com.niklabs.pp"), ("перфект плеер", "com.niklabs.pp")):
        await television.call({"action": "app", "app": name})
        assert fake.shells()[-1][2] == package
    assert sum(1 for a in fake.cmds if a[0] == "connect") == 1                     # подключаемся один раз
    await television.call({"action": "app", "app": "https://rutube.ru/video/1"})   # ссылка — по-прежнему ссылкой
    assert calls[-1][1].endswith("remote/turn_on") and calls[-1][2]["activity"] == "https://rutube.ru/video/1"


async def test_app_without_tv_launcher_entry_and_missing_app():
    none = (0, "** No activities found to run, monkey aborted.\n")
    television, _, fake = adb_tv(lambda a: none if "LEANBACK" in " ".join(a) else None)
    await television.call({"action": "app", "app": "Lampa"})
    assert [s[4] for s in fake.shells()] == ["android.intent.category.LEANBACK_LAUNCHER", "android.intent.category.LAUNCHER"]
    television, _, _ = adb_tv(lambda a: none if a[0] == "-s" else None)
    with pytest.raises(tv.TVError, match="нет приложения Иви"):
        await television.call({"action": "app", "app": "Иви"})


async def test_channel_by_number_opens_perfect_player_first(monkeypatch):
    monkeypatch.setattr(tv, "CHANNEL_WAIT", 0)
    television, _, fake = adb_tv()
    assert await television.call({"action": "channel", "number": 12}) == "Включаю канал 12."
    assert fake.shells() == [("monkey", "-p", "com.niklabs.pp", "-c", "android.intent.category.LEANBACK_LAUNCHER", "1"),
                             ("input", "keyevent", "KEYCODE_1", "KEYCODE_2")]
    television, _, fake = adb_tv(current="com.niklabs.pp")                         # уже открыт — только номер
    await television.call({"action": "channel", "number": 5})
    assert fake.shells() == [("input", "keyevent", "KEYCODE_5")]
    for bad in (None, 0, "много", 10000):
        with pytest.raises(tv.TVError, match="номер канала"):
            await television.call({"action": "channel", "number": bad})
    television.adb = None
    with pytest.raises(tv.TVError, match="JARVIS_TV_ADB"):
        await television.call({"action": "channel", "number": 1})
    assert "channel" in tv.TOOL["input_schema"]["properties"]["action"]["enum"]


async def test_adb_reconnects_once_and_explains_failures():
    state = {"n": 0}

    def flaky(args):
        if args[0] == "-s":
            state["n"] += 1
            if state["n"] == 1:
                return 1, "error: device offline\n"                                 # телевизор спал
        return None

    adb = tv.Adb("192.168.0.184:5555", FakeAdb(flaky))
    await adb.keys("KEYCODE_HOME")
    assert [a[0] for a in adb._run.cmds] == ["connect", "-s", "connect", "-s"]
    with pytest.raises(tv.TVError, match="подтвердите запрос на его экране"):
        await tv.Adb("tv", FakeAdb(lambda a: (1, "error: device unauthorized.\n") if a[0] == "-s" else None)).keys("KEYCODE_1")
    with pytest.raises(tv.TVError, match="отладку по сети"):
        await tv.Adb("tv", FakeAdb(lambda a: (1, "failed to connect to tv:5555: Connection refused\n"))).keys("KEYCODE_1")
    with pytest.raises(tv.TVError, match="не похоже на пакет"):
        await tv.Adb("tv", FakeAdb()).launch("rm -rf /")


async def test_missing_adb_program_is_a_clear_error(monkeypatch):
    async def no_adb(*a, **kw):
        raise FileNotFoundError("adb")

    monkeypatch.setattr(tv.asyncio, "create_subprocess_exec", no_adb)
    with pytest.raises(tv.TVError, match="sudo apt install adb"):
        await tv.run_adb("devices")


def test_home_tab_app_button_uses_adb_when_it_is_set(tmp_path, monkeypatch):
    import importlib

    from fastapi.testclient import TestClient

    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    television, calls, fake = adb_tv()
    api.television = television
    with TestClient(api.app) as client:
        r = client.post("/home/entity/remote.tv/app", json={"app": "Кинопоиск"}, headers={"Authorization": "Bearer t0k"})
        assert r.status_code == 200 and r.json() == {"ok": True, "title": "Кинопоиск", "activity": "ru.kinopoisk.tv"}
        assert fake.shells()[-1][2] == "ru.kinopoisk.tv" and not calls
        fake.reply = lambda a: (1, "failed to connect to 192.168.0.184:5555\n") if a[0] == "connect" else None
        television.adb._connected = False
        r = client.post("/home/entity/remote.tv/app", json={"app": "Иви"}, headers={"Authorization": "Bearer t0k"})
        assert r.status_code == 502 and "отладку по сети" in r.json()["detail"]


# --- каналы по названию и выбор профиля -----------------------------------------------------------

M3U = """#EXTM3U
#EXTINF:-1 group-title="Эфир",Первый канал HD
http://iptv/1
#EXTINF:-1,Первый канал +2
http://iptv/2
#EXTGRP:Эфир
#EXTINF:-1,Россия 1
http://iptv/3
#EXTINF:-1,Матч! ТВ
http://iptv/4
#EXTINF:-1,Матч! Футбол 1
http://iptv/5
#EXTINF:-1 tvg-chno="40",НТВ
http://iptv/6
#EXTINF:-1,ТНТ4
http://iptv/7
#EXTINF:-1,ТНТ
http://iptv/8
"""


def test_m3u_numbers_follow_the_playlist_or_tvg_chno():
    channels = tv.parse_m3u(M3U)
    assert channels[:3] == [(1, "Первый канал HD"), (2, "Первый канал +2"), (3, "Россия 1")]
    assert (40, "НТВ") in channels and channels[-1] == (8, "ТНТ")
    assert tv.parse_m3u("не плейлист") == []


@pytest.mark.parametrize("said,number", [
    ("Первый канал", 1), ("первый", 1), ("россия один", 3), ("Россия-1", 3), ("матч тв", 4),
    ("матч футбол один", 5), ("нтв", 40), ("ТНТ", 8), ("тнт 4", 7), ("первый канал плюс 2", 2), ("первый +2", 2),
])
def test_channel_names_as_spoken_find_the_right_number(said, number):
    assert tv.best_channel(tv.parse_m3u(M3U), said)[0] == number


def test_unknown_channel_is_none():
    assert tv.best_channel(tv.parse_m3u(M3U), "дискавери") is None
    assert tv.best_channel(tv.parse_m3u(M3U), "  ") is None


def playlist_client(state):
    def handler(req):
        state["n"] = state.get("n", 0) + 1
        if state.get("down"):
            return httpx.Response(503)
        return httpx.Response(200, text=M3U)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_channel_by_name_types_its_number_in_perfect_player(monkeypatch):
    monkeypatch.setattr(tv, "CHANNEL_WAIT", 0)
    television, _, fake = adb_tv(current="com.niklabs.pp")
    state = {}
    television.playlist = tv.Playlist("http://iptv/list.m3u", playlist_client(state))
    assert await television.call({"action": "channel", "name": "Россия один"}) == "Включаю Россия 1."
    assert fake.shells()[-1] == ("input", "keyevent", "KEYCODE_3")
    await television.call({"action": "channel", "name": "НТВ"})
    assert fake.shells()[-1] == ("input", "keyevent", "KEYCODE_4", "KEYCODE_0") and state["n"] == 1   # список из памяти
    with pytest.raises(tv.TVError, match="канала «Дискавери» нет в плейлисте"):
        await television.call({"action": "channel", "name": "Дискавери"})
    television.playlist = None
    with pytest.raises(tv.TVError, match="JARVIS_TV_PLAYLIST"):
        await television.call({"action": "channel", "name": "Первый"})


async def test_playlist_keeps_the_old_list_when_the_server_is_down():
    state, now = {}, [0.0]
    pl = tv.Playlist("http://iptv/list.m3u", playlist_client(state), clock=lambda: now[0])
    assert len(await pl.channels()) == 8
    now[0] += tv.PLAYLIST_TTL + 1
    state["down"] = True
    assert len(await pl.channels()) == 8 and state["n"] == 2
    with pytest.raises(tv.TVError, match="не удалось скачать"):
        await tv.Playlist("http://x", playlist_client({"down": True})).channels()


async def test_profile_question_after_launch_is_answered_with_the_current_account(monkeypatch):
    monkeypatch.setattr(tv, "PROFILE_STEP", 0)
    screens = iter(["", "Кто смотрит Иви? Аккаунт текущий"])

    def reply(args):
        if args[0] == "-s" and "uiautomator" in args[3]:
            text = next(screens, "")
            return 0, f'<node text="{text}" />'
        return None

    television, _, fake = adb_tv(reply)
    await television.call({"action": "app", "app": "Иви"})
    await asyncio.gather(*television._jobs)
    assert fake.shells()[-1] == ("input", "keyevent", "KEYCODE_DPAD_CENTER")
    television, _, fake = adb_tv(reply)
    await television.call({"action": "app", "app": "Lampa"})                   # у Лампы профилей нет — не смотрим
    assert not television._jobs and not any("uiautomator" in s[0] for s in fake.shells())


async def test_profile_watch_gives_up_quietly(monkeypatch):
    monkeypatch.setattr(tv, "PROFILE_STEP", 0)
    monkeypatch.setattr(tv, "PROFILE_WAIT", 0.05)
    television, _, fake = adb_tv(lambda a: (0, '<node text="Главная" />') if a[0] == "-s" and "uiautomator" in a[3] else None)
    await television.call({"action": "app", "app": "Кинопоиск"})
    await asyncio.gather(*television._jobs)
    assert not any(s[:2] == ("input", "keyevent") for s in fake.shells())       # ничего не нажали


def test_tv_address_and_playlist_apply_without_restart(tmp_path, monkeypatch):
    import importlib

    from fastapi.testclient import TestClient

    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    monkeypatch.setenv("JARVIS_SETTINGS", str(tmp_path / "settings.json"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_TV_ADB", "JARVIS_TV_PLAYLIST"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    television, _, _ = adb_tv()
    television.adb = television.playlist = None
    api.television = television
    h = {"Authorization": "Bearer t0k"}
    with TestClient(api.app) as client:
        r = client.put("/settings", json={"changes": {"JARVIS_TV_ADB": "192.168.0.50", "JARVIS_TV_PLAYLIST": "http://iptv/x.m3u"}}, headers=h)
        assert r.status_code == 200, r.text
        assert television.adb.host == "192.168.0.50:5555" and television.playlist.url == "http://iptv/x.m3u"
        client.put("/settings", json={"changes": {"JARVIS_TV_PLAYLIST": ""}}, headers=h)
        assert television.playlist is None


async def test_ivi_search_opens_the_film_card_in_the_app(monkeypatch):
    monkeypatch.setattr(tv, "PROFILE_WAIT", 0)
    asked = []

    def ivi(method, path, body):
        if path.startswith("/mobileapi/search"):
            asked.append(path)
            return httpx.Response(200, json={"result": [
                {"id": 1, "title": "Подборка", "object_type": "collection"},
                {"id": 638269, "title": "Интерстеллар (Amediateka)", "object_type": "video", "year": 2014}]})
        return None

    fake = FakeAdb()
    television, _ = make_tv(on_call=ivi)
    television.adb = tv.Adb("192.168.0.184", fake)
    said = await television.call({"action": "search", "query": "интерстеллар", "play": False})
    await asyncio.gather(*television._jobs)
    assert said == "Открыл в Иви: «Интерстеллар (Amediateka)», 2014. Скажите «включи» — начнётся."
    assert fake.shells()[0] == ("am", "start", "-a", "android.intent.action.VIEW", "-d",
                                "https://www.ivi.ru/watch/638269", "-p", "ru.ivi.client")
    with pytest.raises(tv.TVError, match="нужен query"):
        await television.call({"action": "search", "query": " "})


async def test_ivi_search_without_results_or_adb():
    television, _ = make_tv(on_call=lambda m, p, b: httpx.Response(200, json={"result": []}) if "search" in p else None)
    television.adb = tv.Adb("tv", FakeAdb())
    with pytest.raises(tv.TVError, match="не нашлось «nothing»"):      # латиницей Кинопоиск не ищет
        await television.call({"action": "search", "query": "nothing", "app": "иви"})
    television.search_kinopoisk = lambda q: asyncio.sleep(0, result="Нет такого")
    television.start_playing = lambda p: asyncio.sleep(0, result="Смотреть фильм")
    text = await television.call({"action": "search", "query": "нет такого"})
    assert "Кинопоиске" in text
    await asyncio.gather(*television._jobs)
    television.adb = None
    with pytest.raises(tv.TVError, match="JARVIS_TV_ADB"):
        await television.call({"action": "search", "query": "x"})


def test_seek_keys_exist():
    assert tv.KEYS["forward"] == "MEDIA_FAST_FORWARD" and tv.KEYS["rewind"] == "MEDIA_REWIND"
    assert "search" in tv.TOOL["input_schema"]["properties"]["action"]["enum"]


# --- Кинопоиск: экранная клавиатура -----------------------------------------------------------------

def key(label, x, y, focused=False, w=56, h=80):
    return {"label": label, "id": "", "focused": focused, "focusable": True, "box": (x, y, x + w, y + h)}


KEYBOARD = (
    [key(ch, 590 + 68 * i, 180) for i, ch in enumerate("ЙЦУКЕНГШЩЗХ")]
    + [key(ch, 590 + 68 * i, 260 if ch != "Ф" else 258, focused=ch == "Ф", h=80 if ch != "Ф" else 84)
       for i, ch in enumerate("ФЫВАПРОЛДЖЭ")]                       # клавиша в фокусе увеличена
    + [key(ch, 590 + 68 * i, 340) for i, ch in enumerate("ЯЧСМИТЬБЮ")]
    + [key("Пробел", 1202, 340), key("Удалить", 1270, 340)]
    + [key("Рус", 826, 420, w=80, h=70), key("Eng", 918, 420, w=80, h=70), key("123+", 1010, 420, w=80, h=70)]
)


def test_kinopoisk_keyboard_grid_tolerates_the_enlarged_focused_key():
    grid = tv.kp_keyboard(KEYBOARD)
    assert grid["й"] == (0, 0) and grid["ф"] == (1, 0) and grid["э"] == (1, 10) and grid["б"] == (2, 7)
    assert grid[" "] == (2, 9) and "рус" not in grid


def test_kinopoisk_typing_path():
    grid = tv.kp_keyboard(KEYBOARD)
    D, U, L, R, OK = (tv.NAV[k] for k in ("down", "up", "left", "right", "ok"))
    assert tv.kp_moves(grid, (1, 0), "брат") == [[D] + [R] * 7 + [OK], [U, L, L, OK], [L, L, OK], [D, R, R, OK]]
    assert tv.kp_moves(grid, (1, 0), "ф ") == [[OK], [D] + [R] * 9 + [OK]]
    assert tv.kp_typed("Брат 2!") == "брат" and tv.kp_typed("Ёлки  ъ") == "елки ь" and tv.kp_typed("Interstellar") == ""


def test_kinopoisk_results_and_best_title():
    cards = [dict(key(t, x, 600, focused=t == "Брат 2", w=500, h=280)) for t, x in
             (("Брат", 200), ("Брат 2", 710), ("Өкпе Бауыр", 1220))]
    found = tv.kp_cards(KEYBOARD + cards + [{"label": "", "id": "homeButton", "focused": False, "focusable": True,
                                             "box": (0, 320, 290, 390)}])
    assert [c["label"] for c in found] == ["Брат", "Брат 2", "Өкпе Бауыр"]       # ни клавиш, ни меню
    titles = [c["label"] for c in found]
    assert tv.kp_best("брат 2", titles) == 1 and tv.kp_best("брат", titles) == 0
    assert tv.kp_best("иван васильевич", ["Иван Васильевич меняет профессию", "Иван Грозный"]) == 0


def test_ui_dump_parsing():
    xml = ('<node text="Брат 2" resource-id="ru.kinopoisk.tv:id/card" focusable="true" focused="true" '
           'bounds="[692,262][1234,548]" /><node text="" content-desc="Поиск" focusable="false" bounds="[0,0][1,1]" />')
    nodes = tv.parse_ui(xml)
    assert nodes[0] == {"label": "Брат 2", "id": "card", "focused": True, "focusable": True, "box": (692, 262, 1234, 548)}
    assert nodes[1]["label"] == "Поиск" and tv.focused(nodes) is nodes[0]


async def test_kinopoisk_search_answers_at_once_and_works_in_the_background(monkeypatch):
    television, _, _ = adb_tv()
    asked = []

    async def fake_search(query):
        asked.append(query)
        return "Брат 2"

    monkeypatch.setattr(television, "search_kinopoisk", fake_search)
    said = await television.call({"action": "search", "app": "Кинопоиск", "query": "Брат 2"})
    assert said.startswith("Ищу в Кинопоиске «Брат 2»")
    await asyncio.gather(*television._jobs)
    assert asked == ["Брат 2"]
    with pytest.raises(tv.TVError, match="по-русски"):
        await television.call({"action": "search", "app": "кинопоиск", "query": "Interstellar"})
    television.adb = None
    with pytest.raises(tv.TVError, match="JARVIS_TV_ADB"):
        await television.call({"action": "search", "app": "Кинопоиск", "query": "брат"})


def test_find_button_and_steps():
    nodes = [
        {"label": "Продолжить или смотреть сначала?", "id": "", "focused": False, "focusable": False, "box": (0, 0, 900, 80)},
        {"label": "Смотреть сначала", "id": "", "focused": True, "focusable": True, "box": (500, 100, 700, 160)},
        {"label": "Продолжить", "id": "", "focused": False, "focusable": True, "box": (200, 100, 400, 160)},
    ]
    patterns = (r"^\s*(Продолжить|Досмотреть)", r"^\s*Смотреть(?!\s+сначала)")
    assert tv.find_button(nodes, patterns)["label"] == "Продолжить"
    assert tv.step_toward(nodes[1]["box"], nodes[2]["box"]) == tv.NAV["left"]
    assert tv.find_button(nodes[:2], patterns) is None


def test_kp_best_rejects_wrong_film():
    assert tv.kp_best("кровавый спорт", ["Кровавый рассвет", "Спорт"]) == -1


async def test_volume_percent():
    calls = []

    async def runner(*args, timeout=0):
        calls.append(args)
        if args[0] == "connect":
            return 0, "connected to tv"
        return 0, "volume is 23 in range [0..100]"

    adb = tv.Adb("tv", runner)
    assert await adb.volume() == (23, 100)
    assert await adb.volume(40) == (40, 100)
    assert calls[-1][-2:] == ("--set", "40")


async def test_lampa_and_qino_open_their_own_search():
    fake = FakeAdb()
    television, _ = make_tv()
    television.adb = tv.Adb("192.168.0.184", fake)
    said = await television.call({"action": "search", "app": "Lampa", "query": "Кровавый спорт"})
    assert "Lampa" in said
    assert fake.shells()[-1] == ("am", "start", "-a", "android.intent.action.SEARCH", "-n",
                                 "top.rootu.lampa/.MainActivity", "--es", "query", "'Кровавый спорт'")
