"""Музыка в приложении: состояние, «Моя волна» с настройками, плейлисты, поиск, включить найденное, лайки."""
import asyncio
import importlib
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from jarvis import music
from jarvis.music_app import Library


def yt(i, artist="Сплин"):
    return NS(title=f"Песня {i}", artists=[NS(name=artist)], duration_ms=180_000, track_id=f"{i}:5",
              cover_uri=f"avatars.yandex.net/get-music-content/{i}/%%", available=True)


class Ya:
    def __init__(self):
        self.asked = []

    async def init(self):
        return self

    async def users_playlists_list(self):
        return [NS(kind=3, owner=NS(uid=42), uid=42, title="В дорогу", track_count=25, cover=NS(uri="pl/3/%%"), og_image=None)]

    async def users_playlists(self, kind, uid):
        self.asked.append(("playlist", kind, uid))
        return NS(tracks=[NS(track_id="1:5"), NS(track_id="2:5"), NS(track_id="3:5")], title="В дорогу", description="",
                  cover=None, og_image="og/%%")

    async def tracks(self, ids):
        self.asked.append(("tracks", list(ids)))
        return [yt(i.split(":")[0]) for i in ids]

    async def tracks_similar(self, tid):
        return NS(similar_tracks=[yt(8), yt(9)])

    async def search(self, text):
        self.asked.append(("search", text))
        return NS(tracks=NS(results=[yt(1)]), albums=NS(results=[NS(id=7, title="Альбом", year=2001, cover_uri="a/%%", artists=[NS(name="Сплин")])]),
                  artists=NS(results=[NS(id=9, name="Сплин", cover=NS(uri="ar/%%"))]),
                  playlists=NS(results=[NS(kind=4, owner=NS(uid=1), uid=1, title="Рок", track_count=50, cover=None)]))

    async def albums_with_tracks(self, aid):
        return NS(volumes=[[yt(3), yt(4)]], title="Альбом", year=2001, artists=[NS(name="Сплин")], cover_uri="a/%%")

    async def artists_tracks(self, aid, page_size=40):
        return NS(tracks=[yt(5)])

    async def users_likes_tracks(self):
        return NS(tracks=[NS(track_id="1:5")])

    async def users_likes_tracks_add(self, ref):
        self.asked.append(("like", ref))

    async def users_likes_tracks_remove(self, ref):
        self.asked.append(("unlike", ref))

    async def users_dislikes_tracks_add(self, ref):
        self.asked.append(("dislike", ref))

    async def rotor_station_settings2(self, station, mood_energy, diversity, language):
        self.asked.append(("wave", mood_energy, diversity, language))

    async def rotor_station_tracks(self, station, queue=None):
        return NS(batch_id="b", sequence=[NS(track=yt(20)), NS(track=yt(21))])

    async def rotor_station_feedback_radio_started(self, **kw):
        self.asked.append(("started", kw["station"]))

    async def rotor_stations_list(self):
        def st(t, tag, name):
            return NS(station=NS(id=NS(type=t, tag=tag), name=name, icon=NS(background_color="#fff", image_url="ic/%%")))
        return [NS(**{"station": st("mood", "calm", "Спокойное").station}), NS(station=st("genre", "pop", "Поп").station),
                NS(station=st("activity", "run", "Бег").station)]

    async def feed(self):
        return NS(generated_playlists=[NS(type="playlistOfTheDay", data=NS(kind=11, owner=NS(uid=5), uid=5, title="Плейлист дня",
                                                                            description="", track_count=60, cover=NS(uri="d/%%?1"), og_image=None))])

    async def new_releases(self):
        return NS(new_releases=[7])

    async def albums(self, ids):
        return [NS(id=i, title="Новинка", artists=[NS(name="Сплин")], cover_uri="n/%%", year=2026) for i in ids]

    async def chart(self):
        raise RuntimeError("чарт недоступен")          # главная живёт и без одной из частей

    async def users_likes_albums(self):
        return [NS(album=NS(id=7, title="Альбом", artists=[], cover_uri=None, year=2001))]

    async def users_likes_artists(self):
        return [NS(artist=NS(id=9, name="Сплин", cover=None))]

    async def tracks_lyrics(self, tid):
        if tid == "1":
            async def fetch():
                return "Слова"
            return NS(fetch_lyrics_async=fetch)
        raise RuntimeError("нет текста")


class Proc:
    returncode = None

    def __init__(self):
        self._done = asyncio.Event()

    async def wait(self):
        await self._done.wait()
        return 0

    def kill(self):
        self.returncode = -9
        self._done.set()


def make():
    ya = Ya()
    src = music.Yandex("tok", factory=lambda token: ya)

    async def resolve(track):
        return f"https://stream/{track.ref}"

    async def spawn(url, offset, volume=100):
        return Proc()

    tunes = music.Music(sources=[src], spawn=spawn)
    tunes.sources["yandex"].resolve = resolve
    return Library(tunes), ya


async def test_play_found_items_and_see_what_plays():
    lib, ya = make()
    assert lib.state()["state"] == "stopped" and lib.state()["track"] is None
    await lib.play_item("track", "1:5", title="Песня 1")
    st = lib.state()
    assert st["state"] == "playing" and st["now"] == "Песня 1"
    assert st["track"]["title"] == "Песня 1" and st["track"]["cover"] == "https://avatars.yandex.net/get-music-content/1/200x200"
    assert [q["label"] for q in st["queue"]] == ["Сплин — Песня 1", "Сплин — Песня 8", "Сплин — Песня 9"]  # и похожие следом
    assert [q["i"] for q in st["queue"]] == [0, 1, 2]
    await lib.play_item("playlist", "3", "42", "В дорогу")
    assert ("playlist", "3", "42") in ya.asked and lib.state()["now"] == "В дорогу"
    await lib.play_item("album", "7")
    assert lib.state()["track"]["title"] == "Песня 3"
    with pytest.raises(music.MusicError):
        await lib.play_item("podcast", "1")
    assert lib.control("pause").startswith("Пауза") and lib.state()["state"] == "paused"
    lib.player.stop()


async def test_catalog_search_and_playlists():
    lib, _ = make()
    found = await lib.search("сплин")
    assert found["tracks"][0]["cover"].endswith("200x200") and found["albums"][0]["title"] == "Альбом"
    assert found["artists"][0]["cover"] == "https://ar/200x200" and found["playlists"][0]["uid"] == "1"
    pls = await lib.playlists()
    assert pls["own"][0]["title"] == "В дорогу" and pls["specials"][0]["title"] == "Моя волна"


async def test_likes_dislikes_and_wave_settings():
    lib, ya = make()
    await lib.play_item("track", "1:5")
    await lib.refresh_likes()
    assert lib.state()["track"]["liked"] is True                          # уже в «Мне нравится»
    await lib.like("1:5", False)
    assert ("unlike", "1:5") in ya.asked and lib.state()["track"]["liked"] is False
    assert (await lib.dislike("1:5")).startswith("Играет")                # не нравится — сразу следующий
    with pytest.raises(music.MusicError):
        await lib.set_wave("weird", "all", "any")
    await lib.play_query("моя волна", "Моя волна")
    await lib.set_wave("discover", "calm", "russian")
    assert ("wave", "calm", "discover", "russian") in ya.asked
    assert lib.state()["wave"] == {"diversity": "discover", "mood": "calm", "language": "russian"}
    lib.player.stop()


async def test_home_collection_open_and_lyrics():
    lib, ya = make()
    home = await lib.home()
    assert [g["title"] for g in home["stations"]] == ["Настроение", "Занятие"]         # жанры — не сюда
    assert home["stations"][0]["items"][0] == {"id": "mood:calm", "title": "Спокойное", "color": "#fff",
                                               "icon": "https://ic/100x100"}
    assert home["daily"][0]["cover"] == "https://d/200x200" and home["releases"][0]["artist"] == "Сплин"
    assert home["chart"]["tracks"] == []
    col = await lib.collection()
    assert col["likes"] == 1 and col["albums"][0]["title"] == "Альбом" and col["artists"][0]["title"] == "Сплин"
    pl = await lib.open("playlist", "3", "42")
    assert pl["title"] == "В дорогу" and [t["id"] for t in pl["tracks"]] == ["1:5", "2:5", "3:5"]
    assert pl["tracks"][0]["liked"] is True and pl["cover"] == "https://og/200x200".replace("200x200", "400x400")
    al = await lib.open("album", "7")
    assert al["subtitle"] == "Сплин · 2001" and len(al["tracks"]) == 2
    assert (await lib.lyrics("1:5"))["text"] == "Слова" and (await lib.lyrics("2:5"))["text"] == ""


async def test_play_from_the_middle_station_and_queue():
    lib, ya = make()
    await lib.play_item("playlist", "3", "42", "В дорогу", start=2)
    st = lib.state()
    assert st["index"] == 2 and st["track"]["title"] == "Песня 3" and st["endless"] is False
    assert (await lib.add("8:5", next_=True)).startswith("Следующим")
    assert [q["title"] for q in lib.state()["queue"]][2:] == ["Песня 3", "Песня 8"]
    await lib.play_item("station", "mood:calm", title="Спокойное")
    assert ("started", "mood:calm") in ya.asked and lib.state()["endless"] and lib.state()["now"] == "Спокойное"
    assert lib.yandex._station == "mood:calm"
    lib.player.stop()


async def test_without_yandex_says_so():
    lib = Library(music.Music(sources=[]))
    with pytest.raises(music.MusicError, match="не подключена"):
        await lib.playlists()


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_SIMPLE_TOKEN", "")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    monkeypatch.setenv("JARVIS_CAMERAS", "")
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL", "YANDEX_MUSIC_TOKEN"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        yield api, client


def test_music_api_is_for_the_owner(core):
    api, client = core
    h = {"Authorization": "Bearer t0k"}
    assert client.get("/music/state").status_code == 401
    st = client.get("/music/state", headers=h).json()
    assert st["state"] == "stopped" and st["yandex"] is False
    assert client.get("/music/playlists", headers=h).status_code == 400          # без Яндекса — понятная ошибка
    assert client.get("/music/search?q=", headers=h).json()["tracks"] == []
    assert client.post("/music/control", json={"action": "pause"}, headers=h).json()["text"] == "Музыка не играет."
