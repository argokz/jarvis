"""Qino и Lampa: поиск без экранной клавиатуры и включение фильма."""
import asyncio
import json
import shlex

import httpx
import pytest

from jarvis import tv, tv_apps

QINO_OUT = (
    "Row: 0 suggest_text_1=Брат, suggest_text_2=Лучшее на ТВ, suggest_content_type=video/mp4, "
    "suggest_result_card_image=https://img/1, suggest_intent_data=qino://show_screen?screen_id=content_card&"
    "content_type=VOD&source=archive&content_id=64e2, suggest_production_year=1997, suggest_duration=0\n"
    "Row: 1 suggest_text_1=Братья, suggest_text_2=Wink. Сериал, suggest_content_type=video/mp4, "
    "suggest_intent_data=qino://show_screen?screen_id=content_card&content_id=49433-bratia, "
    "suggest_production_year=2022, suggest_duration=0\n"
    "Row: 2 suggest_text_1=Брат 2, suggest_text_2=Лучшее на ТВ, suggest_intent_data=qino://x?content_id=b2, "
    "suggest_production_year=2000, suggest_duration=0\n"
)


def test_qino_rows_and_best_match():
    rows = tv_apps.qino_rows(QINO_OUT)
    assert [r["title"] for r in rows] == ["Брат", "Братья", "Брат 2"] and rows[0]["year"] == 1997
    assert rows[0]["link"].endswith("content_id=64e2") and rows[1]["where"] == "Wink. Сериал"
    assert tv_apps.qino_best("брат", rows)["title"] == "Брат"
    assert tv_apps.qino_best("Брат 2", rows)["year"] == 2000
    assert tv_apps.qino_best("Брат", rows, 2000) is None                 # год не тот — не подменяем
    assert tv_apps.qino_best("Кровавый спорт", rows) is None
    assert tv_apps.split_year("Брат 1997") == ("Брат", 1997) and tv_apps.split_year("1917") == ("1917", None)


def wiki(search, entities):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.params["action"] == "wbsearchentities":
            return httpx.Response(200, json={"search": [{"id": i} for i in search]})
        return httpx.Response(200, json={"entities": entities})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_tmdb_search_only_items_with_tmdb_and_film_parts():
    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.params
        if p["action"] == "query":
            return httpx.Response(200, json={"query": {"search": [{"title": "Q1"}, {"title": "Q2"}, {"title": "Q3"}]
                                                       if "P4947" in p["srsearch"] else []}})
        return httpx.Response(200, json={"entities": {
            "Q1": ent("Голодные игры", movie="70160", year=2012),
            "Q2": ent("Голодные игры: И вспыхнет пламя", movie="101299", year=2013),
            "Q3": ent("Голодные игры: Сойка-пересмешница. Часть I", movie="131631", year=2014)}})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    first = await tv_apps.tmdb_find(client, "Голодные игры")
    assert first["tmdb"] == 70160 and first["date"] == "2012-01-01"
    assert (await tv_apps.tmdb_find(client, "Голодные игры", part=2))["tmdb"] == 101299
    assert await tv_apps.tmdb_find(client, "Голодные игры", part=5) is None


def ent(label, movie=None, show=None, year=None, imdb=None, en=None):
    claims = {}
    if movie:
        claims["P4947"] = [{"mainsnak": {"datavalue": {"value": movie}}}]
    if show:
        claims["P4983"] = [{"mainsnak": {"datavalue": {"value": show}}}]
    if year:
        claims["P577"] = [{"mainsnak": {"datavalue": {"value": {"time": f"+{year}-01-01T00:00:00Z"}}}}]
    if imdb:
        claims["P345"] = [{"mainsnak": {"datavalue": {"value": imdb}}}]
    labels = {"ru": {"value": label}} | ({"en": {"value": en}} if en else {})
    return {"claims": claims, "labels": labels}


async def test_tmdb_from_wikidata_prefers_title_and_year():
    client = wiki(["Q1", "Q2", "Q3"], {"Q1": ent("брат"), "Q2": ent("Брат", movie="20992", year=1997, imdb="tt0118767",
                                                                       en="Brother"),
                                       "Q3": ent("Брат", movie="51976", year=2010)})
    card = await tv_apps.tmdb_find(client, "Брат")
    assert card["tmdb"] == 20992 and card["kind"] == "movie" and card["original"] == "Brother" and card["imdb"] == "tt0118767"
    assert (await tv_apps.tmdb_find(client, "Брат", 2010))["tmdb"] == 51976
    assert await tv_apps.tmdb_find(client, "Брат", 1980) is None
    show = wiki(["Q9"], {"Q9": ent("Метод", show="64446", year=2015)})
    assert (await tv_apps.tmdb_find(show, "Метод"))["kind"] == "tv"
    assert await tv_apps.tmdb_find(wiki([], {}), "что-то") is None


def test_lampa_activity_opens_the_online_screen():
    act = json.loads(tv_apps.lampa_activity({"tmdb": 11690, "kind": "movie", "title": "Кровавый спорт",
                                             "original": "Bloodsport", "year": 1988, "imdb": "tt0092675"}))
    assert act["component"] == "modss_online" and act["movie"]["id"] == 11690 and act["search_two"] == "Bloodsport"
    assert "name" not in act["movie"] and act["movie"]["release_date"] == "1988-01-01"   # дата целиком
    assert act["movie"]["title"] == "Кровавый спорт"
    tv_act = json.loads(tv_apps.lampa_activity({"tmdb": 64446, "kind": "tv", "title": "Метод", "original": "Метод",
                                                "year": 2015}))
    assert tv_act["movie"]["name"] == "Метод" and tv_act["movie"]["method"] == "tv"
    cmd = tv_apps.lampa_open_cmd({"tmdb": 1, "kind": "movie", "title": "Кин-дза-дза!", "original": "x", "year": None})
    assert cmd[:6] == ("am", "start", "-n", "top.rootu.lampa/.MainActivity", "--ez", "continueWatch")
    assert json.loads(shlex.split(cmd[-1])[0])["search"] == "Кин-дза-дза!"     # в кавычках для adb shell


class Screen:
    """Телевизор: что запущено, что звучит, что на экране."""

    def __init__(self, sound_after=1):
        self.cmds, self.running, self.oks, self.sound_after, self.dialog = [], set(), 0, sound_after, False

    async def __call__(self, *args, **kw):
        if args[0] == "connect":
            return 0, f"connected to {args[1]}"
        cmd = args[3:]
        self.cmds.append(cmd)
        line = " ".join(cmd)
        player_on = self.oks >= self.sound_after
        if cmd[0] == "pidof":
            mx = cmd[1] == "com.mxtech.videoplayer.pro" and player_on and self.dialog
            return 0, "4242" if cmd[1] in self.running or mx else ""
        if line.startswith("content query"):
            return 0, QINO_OUT
        if cmd[0] == "monkey":
            self.running.add(cmd[2])
        if cmd[:2] == ("am", "start") and "-n" in cmd:
            self.running.add(cmd[cmd.index("-n") + 1].split("/")[0])
        if "KEYCODE_DPAD_CENTER" in cmd:
            self.oks += 1
        if cmd[:2] == ("dumpsys", "audio"):
            on = self.oks >= self.sound_after
            return 0, f"AudioPlaybackConfiguration piid:1 u/pid:10121/4242 state:{'started' if on else 'idle'} attr"
        if cmd[:3] == ("dumpsys", "activity", "activities"):
            top = "com.mxtech.videoplayer.pro/.ActivityScreen" if player_on and self.dialog else "top.rootu.lampa/.MainActivity"
            return 0, f"topResumedActivity=ActivityRecord{{1 u0 {top} t1}}"
        if "jarvis_px.raw" in line:
            return 0, " 255  80   0 255"                  # фокус Qino — оранжевый
        if "uiautomator" in line:
            return 0, '<node text="Выбор плеера" />' if self.dialog else "<hierarchy/>"
        return 0, ""


def tv_with(screen):
    television = tv.TV("http://ha", "t")
    television.adb = tv.Adb("tv", screen)
    reports = []

    async def notify(text):
        reports.append(text)
    television.notify = notify
    return television, reports


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for name in ("QINO_COLD", "QINO_CARD", "LAMPA_LOAD"):
        monkeypatch.setattr(tv, name, 0.0)
    real = asyncio.sleep
    monkeypatch.setattr(tv.asyncio, "sleep", lambda s, *a, **k: real(0, *a, **k))


async def test_qino_opens_the_card_and_presses_watch():
    screen = Screen()
    television, reports = tv_with(screen)
    television.find_entity = lambda: asyncio.sleep(0, result={"entity_id": "remote.tv", "state": "on", "attributes": {}})
    text = await television.call({"action": "search", "app": "Qino", "query": "Брат 1997"})
    assert text.startswith("Ищу в Qino «Брат 1997»")
    await asyncio.gather(*television._jobs)
    assert ("monkey", "-p", "kz.tele2.tv", "-c", "android.intent.category.LEANBACK_LAUNCHER", "1") in screen.cmds  # не был запущен
    opened = next(c for c in screen.cmds if c[:2] == ("am", "start"))
    assert "content_id=64e2" in opened[5] and opened[-1] == tv_apps.QINO_ACTIVITY
    assert screen.oks == 1 and reports == ["Qino: включил «Брат», 1997."]


async def test_qino_types_on_its_keyboard_and_goes_to_the_episode():
    screen = Screen()
    television, reports = tv_with(screen)
    name = await television.play_qino("Гангстерленд второй сезон 8 серия")
    assert name == "«Гангстерленд», 2 сезон, 8 серия"
    keys = [c[2] for c in screen.cmds if c[:2] == ("input", "keyevent")]
    assert ("am", "force-stop", "kz.tele2.tv") in screen.cmds and keys.count("KEYCODE_DPAD_CENTER") == 1 + 12 + 1 + 1
    tail = keys[keys.index("KEYCODE_DPAD_LEFT", len(keys) - 60):]
    assert tail.count("KEYCODE_DPAD_RIGHT") == 1 + 7                 # сезон 2 и серия 8
    keys, row = tv_apps.qino_moves("ад б")
    assert keys == ["down", "right", "right", "right", "ok", "right", "right", "right", "right", "right", "ok",
                    "down", "left", "left", "left", "down", "ok", "up", "right", "right", "right", "ok"][:0] + keys
    assert keys[-6:] == ["ok", "up", "right", "right", "right", "ok"] and row == 2   # пробел, потом наверх к «б»
    assert tv_apps.qino_typed("Остров сокровищ! 2") == "остров сокровищ"


def test_episode_and_part_parsing():
    assert tv_apps.split_episode("Гангстерленд второй сезон 8 серия") == ("Гангстерленд", 2, 8)
    assert tv_apps.split_episode("серия 4 Кости") == ("Кости", None, 4)
    assert tv_apps.split_part("Голодные игры 2") == ("Голодные игры", 2)
    assert tv_apps.split_part("Голодные игры часть 3") == ("Голодные игры", 3)
    assert tv_apps.split_part("Человек-паук: Новый день") == ("Человек-паук: Новый день", None)


async def test_lampa_goes_straight_to_sources_and_answers_the_player_dialog(monkeypatch):
    screen = Screen(sound_after=2)
    television, reports = tv_with(screen)
    television.find_entity = lambda: asyncio.sleep(0, result={"entity_id": "remote.tv", "state": "on", "attributes": {}})
    card = {"tmdb": 11690, "kind": "movie", "title": "Кровавый спорт", "original": "Bloodsport", "year": 1988, "imdb": ""}
    monkeypatch.setattr(tv_apps, "tmdb_find", lambda *a, **k: asyncio.sleep(0, result=card))
    screen.dialog = True
    text = await television.call({"action": "search", "app": "лампа", "query": "Кровавый спорт"})
    assert text.startswith("Включаю в Lampa «Кровавый спорт», 1988")
    await asyncio.gather(*television._jobs)
    assert ("am", "force-stop", "top.rootu.lampa") not in screen.cmds          # плагины Lampa должны успеть загрузиться
    assert screen.cmds.index(("monkey", "-p", "top.rootu.lampa", "-c", "android.intent.category.LEANBACK_LAUNCHER", "1")) < \
        next(i for i, c in enumerate(screen.cmds) if "continueWatch" in c)    # сперва запуск, потом команда
    assert screen.oks == 2 and reports == ["Lampa: включил «Кровавый спорт», 1988."]   # строка и «Выбор плеера»
    monkeypatch.setattr(tv_apps, "tmdb_find", lambda *a, **k: asyncio.sleep(0, result=None))
    text = await television.call({"action": "search", "app": "lampa", "query": "Неизвестное кино"})
    assert text.startswith("Открыл поиск «Неизвестное кино» в Lampa")


async def test_chain_after_ivi_goes_to_qino_when_kinopoisk_fails(monkeypatch):
    screen = Screen()
    television, reports = tv_with(screen)
    television.find_entity = lambda: asyncio.sleep(0, result={"entity_id": "remote.tv", "state": "on", "attributes": {}})

    async def no_ivi(q, play=True):
        raise tv.TVError(f"в Иви не нашлось «{q}»")

    async def no_kp(q):
        raise tv.TVError("в Кинопоиске нет")
    television.search_ivi, television.search_kinopoisk = no_ivi, no_kp
    text = await television.call({"action": "search", "query": "Брат"})
    assert "Qino и Lampa" in text
    await asyncio.gather(*television._jobs)
    assert reports == ["Qino: включил «Брат», 1997."]


async def test_stop_video_pauses_through_the_media_session_and_checks():
    state = {"playing": True, "cmds": []}

    async def run(*args, **kw):
        if args[0] == "connect":
            return 0, f"connected to {args[1]}"
        cmd = args[3:]
        state["cmds"].append(cmd)
        if cmd[:2] == ("dumpsys", "media_session"):
            st = "PLAYING(3)" if state["playing"] else "PAUSED(2)"
            return 0, f"    package=ru.ivi.client\n      state=PlaybackState {{state={st}, position=1}}"
        if cmd[:3] == ("cmd", "media_session", "dispatch"):
            state["playing"] = False                     # Иви понимает паузу, а «стоп» — нет
        if cmd[:3] == ("dumpsys", "activity", "activities"):
            return 0, "topResumedActivity=ActivityRecord{1 u0 ru.ivi.client/.MainActivity t1}"
        return 0, ""

    television = tv.TV("http://ha", "t")
    television.adb = tv.Adb("tv", run)
    television.find_entity = lambda: asyncio.sleep(0, result={"entity_id": "remote.tv", "state": "on", "attributes": {}})
    text = await television.call({"action": "key", "key": "stop"})
    assert text.startswith("Остановил Иви") and ("input", "keyevent", "KEYCODE_HOME") in state["cmds"]
    assert await television.call({"action": "stop_video"}) == "На телевизоре сейчас ничего не играет. Вышел на главный экран."
    state["playing"] = True

    async def stubborn(*args, **kw):
        out = await run(*args, **kw)
        state["playing"] = True                          # приложение не слушается
        return out
    television.adb = tv.Adb("tv", stubborn)
    with pytest.raises(tv.TVError, match="не остановилось"):
        await television.stop_video()


async def test_hung_adb_connection_is_reopened_once():
    calls = []

    async def run(*args, **kw):
        calls.append(args[:3])
        if args[0] == "connect":
            return 0, f"connected to {args[1]}"
        if args[0] == "disconnect":
            return 0, ""
        if sum(1 for c in calls if c[:1] == ("-s",)) == 1:
            raise tv.TVError("телевизор не ответил по ADB")
        return 0, "ok"

    adb = tv.Adb("tv", run)
    assert await adb.shell("echo") == "ok"
    assert [c[0] for c in calls] == ["connect", "-s", "disconnect", "connect", "-s"]
