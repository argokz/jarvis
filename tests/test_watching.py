"""Кино на телевизоре: что играет (разбор dumpsys), история и где остановились, заметки в Obsidian,
«продолжи сериал», новые серии, новинки и советы."""
import importlib
import json

import pytest
from fastapi.testclient import TestClient

from jarvis import tv as tv_mod, watching
from jarvis.store import Store

# так телевизор отвечает на самом деле (Xiaomi, Иви); позиция и состояние — подставляем
DUMP = """85900.12 160000.00
  Sessions Stack - have 2 sessions:
    ru.ivi.client.player.MediaSessionController$MediaSessionController21 ru.ivi.client/ru.ivi.client.player.MediaSessionController$MediaSessionController21 (userId=0)
      package=ru.ivi.client
      active=true
      state=PlaybackState {{state={state}, position={pos}, buffered position=0, speed=1.0, updated=85890120, actions=894, custom actions=[], active item id=-1, error=null}}
      metadata: size=5, description={desc}
    BluetoothMediaBrowserService com.android.bluetooth/BluetoothMediaBrowserService (userId=0)
      package=com.android.bluetooth
      state=PlaybackState {{state=ERROR(7), position=0, buffered position=0, speed=0.0, updated=32597, actions=0, custom actions=[], active item id=-1, error=Звук через Bluetooth отключен}}
      metadata: null
"""


def dump(state="PLAYING(3)", pos=600_000, desc="2025, Россия, Военные, Драмы, По следу зверя, null"):
    return DUMP.format(state=state, pos=pos, desc=desc)


def test_parse_what_plays_and_where():
    s, pos = watching.current(dump())
    assert s.package == "ru.ivi.client" and s.state == "playing"
    assert pos == pytest.approx(610.0)                    # 600 с + 10 с с момента updated
    assert watching.describe(s.fields)["title"] == "По следу зверя"
    assert watching.current(dump(state="NONE(0)")) is None  # прошлые метаданные без игры — не просмотр
    assert watching.current(dump(state="PAUSED(2)"))[1] == 600.0


def test_season_and_episode_from_titles_and_screen():
    d = watching.describe(["Чёрная весна", "2 сезон, 5 серия"])
    assert (d["title"], d["season"], d["episode"]) == ("Чёрная весна", 2, 5)
    d = watching.describe(["Breaking Bad S03E07"])
    assert (d["title"], d["season"], d["episode"]) == ("Breaking Bad", 3, 7)
    d = watching.describe(["Мир Дикого запада"], screen="Мир Дикого запада Сезон 1 Серия 4 Пауза")
    assert (d["season"], d["episode"]) == (1, 4)
    assert watching.where_text({"season": 1, "episode": 4, "position": 1390}) == "1 сезон, 4 серия, на 23:10"


class Adb:
    def __init__(self):
        self.out, self.calls, self.screen = dump(), [], ""

    async def shell(self, *cmd, check=True, timeout=None):
        self.calls.append(cmd)
        return self.out

    async def screen_text(self):
        return self.screen

    async def keys(self, *codes):
        self.calls.append(("keys", *codes))

    async def ui(self):
        return [{"label": w, "id": "", "focused": i == 0, "focusable": True, "box": (0, 0, 10, 10)}
                for i, w in enumerate(self.screen.split()) if w in ("Смотреть", "Продолжить")]

    async def launch(self, package):
        self.calls.append(("launch", package))


class TV:
    press_button = tv_mod.TV.press_button

    def __init__(self):
        self.adb, self.calls = Adb(), []

    async def call(self, args):
        self.calls.append(args)
        return "ok"


class Ivi:
    def __init__(self):
        self.last = [1, 12]

    async def find(self, title):
        return {"ivi_id": 18862, "title": "По следу зверя", "kind": "series", "year": 2025, "rating": 8.6,
                "poster": "https://p/1.jpg", "about": "", "last": list(self.last), "url": "https://www.ivi.ru/watch/po-sledu-zverya"}

    async def catalog(self, kind, sort="new", n=30):
        if kind == "movie":
            return [{"ivi_id": 1, "title": "Вышка 2", "kind": "movie", "year": 2026, "rating": 7.9, "poster": "", "about": "о вышке",
                     "last": None, "url": "u1"},
                    {"ivi_id": 2, "title": "Плохое кино", "kind": "movie", "year": 2026, "rating": 4.0, "poster": "", "about": "",
                     "last": None, "url": "u2"}]
        return [{"ivi_id": 18862, "title": "По следу зверя", "kind": "series", "year": 2025, "rating": 8.6, "poster": "",
                 "about": "", "last": [1, 12], "url": "u3"}]


@pytest.fixture
def w(tmp_path):
    clock = [1_000_000.0]
    told = []

    async def notify(text):
        told.append(text)

    async def ask(prompt):
        assert "По следу зверя" in prompt and "Вышка 2" in prompt
        return 'Вот: [{"id": 1, "why": "напряжённо"}, {"title": "Брат", "year": 1997, "why": "классика"}]'

    w = watching.Watching(Store(tmp_path / "j.db"), tmp_path / "vault", TV(), ask, notify, ivi=Ivi(),
                          clock=lambda: clock[0], data=tmp_path / "recs.json")
    w.clock_ref, w.told = clock, told
    return w


async def drain(w):
    for job in list(w._jobs):
        await job


async def test_history_notes_and_where_we_stopped(w):
    await w.poll()
    await drain(w)
    s = w.find()
    assert s["title"] == "По следу зверя" and s["app"] == "Иви" and s["ivi_id"] == 18862 and s["kind"] == "series"
    w.tv.adb.out = dump(pos=1_200_000, desc="По следу зверя, 1 сезон, 5 серия, null")
    w.clock_ref[0] += 30
    await w.poll()
    s = w.find("по следу")
    assert (s["season"], s["episode"]) == (1, 5) and s["position"] == pytest.approx(1210) and s["watched"] == pytest.approx(30)
    note = (w.folder / "Сериалы" / "По следу зверя.md").read_text()
    assert "сезон: 1" in note and "серия: 5" in note and "## Мои заметки" in note
    # свои заметки владельца не трогаем
    path = w.folder / "Сериалы" / "По следу зверя.md"
    path.write_text(path.read_text() + "Мне нравится Сафронов\n")
    w.tv.adb.out = ""
    await w.poll()                                       # выключили — заметка дописана, ничего не идёт
    assert w.now is None and "Мне нравится Сафронов" in path.read_text()
    assert "[[Сериалы/По следу зверя|По следу зверя]]" in (w.folder / "Кино.md").read_text()
    assert (await w.call({"action": "where"})).startswith("«По следу зверя»: остановились — 1 сезон, 5 серия, на 20:10")


async def test_paused_without_episode_reads_screen(w):
    w.tv.adb.out = dump(state="PAUSED(2)", desc="Мир Дикого запада, null, null")
    w.tv.adb.screen = "Мир Дикого запада Сезон 2 Серия 3"
    await w.poll()
    s = w.find("мир дикого запада")
    assert (s["season"], s["episode"]) == (2, 3)


async def test_pause_reveals_the_player_panel_once_for_episode_and_length(w):
    w.tv.adb.out = dump(state="PAUSED(2)", pos=148_872)
    shown = []

    async def screen():
        return "По следу зверя Серия 10, Сезон 1 Качество 02:28 46:12 Все серии и сезоны" if shown else ""

    async def keys(*codes):
        shown.append(codes)

    w.tv.adb.screen_text, w.tv.adb.keys = screen, keys
    await w.poll()
    s = w.find()
    assert shown == [("KEYCODE_DPAD_UP",)]                                # панель показали одной кнопкой
    assert (s["season"], s["episode"], s["duration"]) == (1, 10, 2772.0)
    assert watching.where_text(s) == "1 сезон, 10 серия, на 2:28 из 46:12"
    w.clock_ref[0] += 30
    await w.poll()
    assert len(shown) == 1                                                # на этой же паузе — больше не жмём
    w.tv.adb.out = dump(pos=200_000)
    w.clock_ref[0] += 30
    await w.poll()                                                        # пошло — серия и длительность остались
    assert (w.find()["episode"], w.find()["duration"]) == (10, 2772.0)


async def test_continue_opens_the_app_and_presses_play(w):
    with pytest.raises(watching.WatchError, match="пустая"):
        await w.resume()
    await w.poll()
    await drain(w)
    w.tv.adb.screen = "По следу зверя Смотреть Вышла новая серия"
    text = await w.call({"action": "continue"})
    assert text.startswith("Продолжаю «По следу зверя» в Иви")
    assert {"action": "power_on"} in w.tv.calls
    assert ("am", "start", "-a", "android.intent.action.VIEW", "-d", "https://www.ivi.ru/watch/po-sledu-zverya", "-p", "ru.ivi.client") in w.tv.adb.calls
    await drain(w)
    assert ("keys", "KEYCODE_DPAD_CENTER") in w.tv.adb.calls
    # приложение, которое листать не умеем: просто открываем
    w.db.execute("UPDATE watch_shows SET package='top.rootu.lampa', app='Lampa'")
    assert "Открыл Lampa" in await w.resume("по следу зверя")


async def test_new_episode_is_told_once(w):
    await w.poll()
    await drain(w)
    assert await w.check_new() == []                     # ничего не поменялось
    w.ivi.last = [1, 13]
    said = await w.check_new()
    assert said and "1 сезон, 13 серия" in said[0] and w.told == said
    assert await w.check_new() == []


async def test_novelties_recommendations_and_watchlist(w):
    await w.poll()
    await drain(w)
    new = await w.novelties()
    assert [i["title"] for i in new] == ["Вышка 2"]      # просмотренное и низкий рейтинг — мимо
    recs = await w.recommend("напряжённое")
    # «Брат» Иви не нашёл (фейк вернул другое название) — советуем без ссылки, а не чужую карточку
    assert [(i["title"], i["ivi_id"]) for i in recs["items"]] == [("Вышка 2", 1), ("Брат", None)]
    assert json.loads((w.data).read_text())["wish"] == "напряжённое"
    assert "## Советую" in (w.folder / "Кино.md").read_text()
    it = await w.remember("Вышка 2", recs["items"][0])
    assert w.watchlist()[0]["title"] == "Вышка 2" and it["ivi_id"] == 1
    assert "## Хочу посмотреть" in (w.folder / "Кино.md").read_text()
    w.set_status(w.find()["key"], "finished")
    assert w.find()["status"] == "finished"


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_SIMPLE_TOKEN", "")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    monkeypatch.setenv("JARVIS_CAMERAS", "")
    monkeypatch.setenv("JARVIS_SETTINGS", str(tmp_path / "settings.json"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL", "YANDEX_MUSIC_TOKEN", "JARVIS_TV_ADB"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        yield api, client


def test_watch_api_is_for_the_owner(core):
    api, client = core
    h = {"Authorization": "Bearer t0k"}
    assert client.get("/watch/state").status_code == 401
    st = client.get("/watch/state", headers=h).json()
    assert st["enabled"] is False and st["shows"] == []
    assert client.post("/watch/continue", json={}, headers=h).status_code == 400   # продолжать нечего


async def test_screen_of_another_app_is_not_read(w):
    w.tv.adb.out = "topResumedActivity=ActivityRecord{1 u0 org.smarttube.stable/.Main t1}"
    assert not await w._in_front("ru.ivi.client")
    w.tv.adb.out = "topResumedActivity=ActivityRecord{1 u0 ru.ivi.client/.activity.MainActivity t1}"
    assert await w._in_front("ru.ivi.client")


async def test_suggest_lists_films_by_actor_and_marks_ivi(w):
    async def ask(prompt):
        assert "Ван Дамм" in prompt
        return '[{"title": "Кровавый спорт", "year": 1988}, {"title": "По следу зверя", "year": 2025}]'
    w.ask = ask
    text = await w.call({"action": "suggest", "query": "фильм с Ван Даммом"})
    assert text == "Варианты: 1) «Кровавый спорт», 1988; 2) «По следу зверя», 2025 — есть в Иви. Какой включить?"
