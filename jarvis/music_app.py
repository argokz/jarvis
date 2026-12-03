"""Музыка в приложении: что играет, кнопки, «Моя волна» с настройками, свои плейлисты, поиск, лайки.

Играет по-прежнему компьютер (music.Player, ffplay) — приложение только управляет. Каталог и лайки — Яндекс
Музыка через тот же клиент, что и голосовые команды.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from . import music

log = logging.getLogger(__name__)

# «Моя волна»: настройки как в приложении Яндекс Музыки
DIVERSITY = {"default": "по умолчанию", "favorite": "любимое", "discover": "незнакомое", "popular": "популярное"}
MOOD = {"all": "любое", "active": "бодрое", "fun": "весёлое", "calm": "спокойное", "sad": "грустное"}
LANGUAGE = {"any": "любой", "russian": "русский", "not-russian": "иностранный", "without-words": "без слов"}
SPECIALS = [  # подборки Яндекса: запрос, который понимает music.Yandex
    {"id": "wave", "title": "Моя волна", "query": "моя волна"},
    {"id": "likes", "title": "Мне нравится", "query": "мне нравится"},
    {"id": "day", "title": "Плейлист дня", "query": "плейлист дня"},
    {"id": "dejavu", "title": "Дежавю", "query": "дежавю"},
    {"id": "premiere", "title": "Премьера", "query": "премьера"},
    {"id": "stash", "title": "Тайник", "query": "тайник"},
]


# Волны по настроению и занятию — как «Свели в AI-сет» и «Настроить» в приложении Яндекса
STATION_GROUPS = [("Настроение", "mood"), ("Занятие", "activity"), ("Эпоха", "epoch"), ("Для вас", "personal")]
LISTS_TTL = 600          # лента и коллекция меняются нечасто: столько секунд отдаём из памяти
OPEN_MAX = 300           # столько треков показываем в плейлисте или альбоме


def cover(uri: str | None, size: str = "200x200") -> str:
    if not uri:
        return ""
    uri = uri.split("?")[0]
    return f"https://{uri.replace('%%', size)}" if "%%" in uri else f"https://{uri}"


def _artists(x) -> str:
    return ", ".join(a.name for a in (getattr(x, "artists", None) or []) if getattr(a, "name", None))


def _pl_cover(pl) -> str:
    c = getattr(pl, "cover", None)
    uri = getattr(c, "uri", None) if c else None
    if not uri and c is not None and getattr(c, "items_uri", None):
        uri = c.items_uri[0]
    return cover(uri) or cover(getattr(pl, "og_image", None))


class Library:
    def __init__(self, tunes: music.Music):
        self.tunes = tunes
        self._likes: set[str] | None = None
        self.wave_settings = {"diversity": "default", "mood": "all", "language": "any"}
        self._cache: dict[str, tuple[float, object]] = {}

    @property
    def now(self) -> str:
        return self.player.now

    @now.setter
    def now(self, value: str) -> None:
        self.player.now = value
        self.player.save()

    @property
    def player(self) -> music.Player:
        return self.tunes.player

    @property
    def yandex(self) -> music.Yandex | None:
        y = self.tunes.sources.get("yandex")
        return y if isinstance(y, music.Yandex) else None

    async def _client(self):
        if not self.yandex:
            raise music.MusicError("Яндекс Музыка не подключена (нужен токен в настройках)")
        return await self.yandex.client()

    # --- что играет -----------------------------------------------------------------------------
    def state(self) -> dict:
        p = self.player
        t = p.current
        pos = p.offset + ((p.clock() - p._started) if p.state == "playing" and p._started else 0.0)
        return {
            "state": p.state, "now": self.now if p.active else "",
            "track": {"title": t.title, "artist": t.artist, "duration": t.duration, "ref": t.ref, "source": t.source,
                      "cover": getattr(t, "cover", ""), "liked": bool(self._likes and t.ref.split(":")[0] in self._likes)} if t else None,
            "position": round(min(pos, t.duration or pos), 1) if t else 0,
            "index": p.index, "queue": self._queue_view() if p.active else [],
            "level": p.level, "muted": p.muted, "error": p.error, "wave": self.wave_settings,
            "yandex": bool(self.yandex), "output": p.output, "tv": p.tv_out is not None,
            "repeat": p.repeat, "endless": p._more is not None,
            "outputs": sorted(p.outputs), "places": self.places(),
        }

    def places(self) -> list[dict]:
        """Где можно играть сейчас: компьютер, ТВ, Станция и устройства с открытым приложением."""
        p = self.player
        out = [{"id": "pc", "name": "Компьютер"}]
        if "tv" in p.sinks:
            out.append({"id": "tv", "name": "Телевизор"})
        if "station" in p.sinks:
            out.append({"id": "station", "name": "Яндекс Станция"})
        for dev, name in sorted((p.devices() if p.devices else {}).items(), key=lambda x: x[1]):
            # окно Jarvis на компьютере — тоже устройство; подписываем, чтобы не путать со звуком самого ПК
            out.append({"id": f"dev:{dev}", "name": f"{name} — окно Jarvis" if name.startswith("Компьютер") else name})
        return out

    def _queue_view(self) -> list[dict]:
        """Очередь вокруг текущего трека: немного сыгранного и то, что дальше. i — номер в очереди для «включить»."""
        p = self.player
        lo = max(0, p.index - 10)
        return [{"i": i, "label": q.label, "title": q.title, "artist": q.artist, "cover": getattr(q, "cover", ""),
                 "duration": q.duration, "ref": q.ref} for i, q in enumerate(p.queue[lo:p.index + 60], lo)]

    def control(self, action: str, seconds: float | None = None) -> str:
        return self.player.control(action, seconds)

    def volume(self, level: int | None, muted: bool | None) -> None:
        self.player.set_level(level, muted)

    async def play_query(self, query: str, title: str = "") -> str:
        said = await self.tunes.play({"query": query})
        self.now = title or query
        return said

    # --- каталог ----------------------------------------------------------------------------------
    async def playlists(self) -> dict:
        client = await self._client()
        own = []
        with contextlib.suppress(Exception):
            for pl in await client.users_playlists_list():
                own.append({"kind": pl.kind, "uid": pl.owner.uid if pl.owner else pl.uid, "title": pl.title,
                            "count": pl.track_count, "cover": cover(getattr(pl.cover, "uri", None) if pl.cover else None)
                            or cover(getattr(pl, "og_image", None))})
        return {"specials": SPECIALS, "own": own}

    async def search(self, text: str) -> dict:
        client = await self._client()
        res = await client.search(text)
        out = {"tracks": [], "albums": [], "artists": [], "playlists": []}
        if not res:
            return out
        for t in (res.tracks.results if res.tracks else [])[:10]:
            out["tracks"].append({"id": str(t.track_id), "title": t.title,
                                  "artist": ", ".join(a.name for a in (t.artists or []) if a.name),
                                  "cover": cover(t.cover_uri), "duration": (t.duration_ms or 0) / 1000})
        for a in (res.albums.results if res.albums else [])[:6]:
            out["albums"].append({"id": str(a.id), "title": a.title, "year": a.year, "cover": cover(a.cover_uri),
                                  "artist": ", ".join(x.name for x in (a.artists or []) if x.name)})
        for a in (res.artists.results if res.artists else [])[:6]:
            out["artists"].append({"id": str(a.id), "title": a.name,
                                   "cover": cover(getattr(a.cover, "uri", None) if a.cover else None)})
        for p in (res.playlists.results if res.playlists else [])[:6]:
            out["playlists"].append({"id": str(p.kind), "uid": str(p.owner.uid if p.owner else p.uid), "title": p.title,
                                     "count": p.track_count, "cover": cover(getattr(p.cover, "uri", None) if p.cover else None)})
        return out

    async def _raw_tracks(self, client, kind: str, item_id: str, uid: str = "", limit: int = 60) -> list:
        if kind == "track":
            first = await client.tracks([item_id])
            similar = []
            with contextlib.suppress(Exception):
                sim = await client.tracks_similar(item_id)
                similar = list(sim.similar_tracks or [])[:24] if sim else []
            return [*first, *similar]
        if kind == "album":
            album = await client.albums_with_tracks(item_id)
            return [t for volume in (album.volumes or []) for t in volume] if album else []
        if kind == "artist":
            return (await client.artists_tracks(item_id, page_size=min(limit, 100))).tracks
        if kind == "playlist":
            pl = await client.users_playlists(item_id, uid or None)
            shorts = (pl.tracks or await pl.fetch_tracks_async())[:limit]
            return await client.tracks([s.track_id for s in shorts])
        if kind == "likes":
            likes = await client.users_likes_tracks()
            found = await client.tracks([t.track_id for t in (likes.tracks if likes else [])[:limit]])
            return [t for t in found if getattr(t, "type", None) in (None, "music")]
        if kind == "chart":
            ch = await client.chart()
            return [x.track for x in (ch.chart.tracks if ch and ch.chart else [])][:limit]
        raise music.MusicError(f"не знаю, как включить «{kind}»")

    async def play_item(self, kind: str, item_id: str, uid: str = "", title: str = "", start: int = 0) -> str:
        """Включить: трек (и похожие за ним), альбом, исполнителя, плейлист, «Мне нравится», чарт, волну
        (kind=station, id вида «mood:calm»). start — с какого трека списка начать."""
        y = self.yandex
        client = await self._client()
        if kind == "station":
            tracks = await y.station(item_id)
            if not tracks:
                raise music.MusicError("волна пуста")
            self.player.play(tracks, y.more)
            self.now = title or "Волна"
            return music.spoken(tracks[0].label)
        found = await self._raw_tracks(client, kind, item_id, uid, OPEN_MAX if start else 60)
        tracks = [t for t in map(y._track, found) if t]
        if not tracks:
            raise music.MusicError("здесь нечего играть")
        start = max(0, min(start, len(tracks) - 1))
        self.player.play(tracks)
        if start:
            self.player.jump(start)
        self.now = title or tracks[start].label
        return music.spoken(tracks[start].label)

    async def add(self, ref: str, next_: bool) -> str:
        """Трек в очередь: следующим или в конец."""
        client = await self._client()
        tracks = [t for t in map(self.yandex._track, await client.tracks([ref])) if t]
        return self.player.add(tracks, next_)

    # --- лента, коллекция, списки -----------------------------------------------------------------
    async def _cached(self, key: str, fn, fresh: bool = False):
        hit = self._cache.get(key)
        if hit and not fresh and time.monotonic() - hit[0] < LISTS_TTL:
            return hit[1]
        value = await fn()
        self._cache[key] = (time.monotonic(), value)
        return value

    def _tdict(self, t) -> dict:
        likes = self._likes or set()
        return {"id": str(t.track_id), "title": t.title or "без названия", "artist": _artists(t),
                "cover": cover(getattr(t, "cover_uri", None)), "duration": (getattr(t, "duration_ms", 0) or 0) / 1000,
                "liked": str(t.track_id).split(":")[0] in likes,
                "available": getattr(t, "available", True) is not False}

    async def home(self, fresh: bool = False) -> dict:
        """Главная, как в Яндекс Музыке: волны по настроению и занятию, плейлисты дня, новинки, чарт."""
        return await self._cached("home", self._home, fresh)

    async def _home(self) -> dict:
        client = await self._client()
        await self._load_likes(client)

        async def stations():
            res = await client.rotor_stations_list()
            groups = {g: [] for _, g in STATION_GROUPS}
            for r in res or []:
                st = r.station
                if st.id.type in groups:
                    icon = st.icon
                    groups[st.id.type].append({"id": f"{st.id.type}:{st.id.tag}", "title": st.name,
                                               "color": getattr(icon, "background_color", "") or "",
                                               "icon": cover(getattr(icon, "image_url", None), "100x100")})
            return [{"title": t, "items": groups[g]} for t, g in STATION_GROUPS if groups[g]]

        async def daily():
            feed = await client.feed()
            return [{"kind": str(p.data.kind), "uid": str(p.data.owner.uid if p.data.owner else p.data.uid),
                     "title": p.data.title, "about": getattr(p.data, "description", "") or "",
                     "count": p.data.track_count, "cover": _pl_cover(p.data)}
                    for p in (feed.generated_playlists if feed else []) if p.data]

        async def releases():
            nr = await client.new_releases()
            albums = await client.albums((nr.new_releases if nr else [])[:16])
            return [{"id": str(a.id), "title": a.title, "artist": _artists(a), "cover": cover(a.cover_uri),
                     "year": a.year} for a in albums or []]

        async def chart():
            ch = await client.chart()
            return {"title": ch.chart.title if ch and ch.chart else "Чарт",
                    "tracks": [self._tdict(x.track) for x in (ch.chart.tracks if ch and ch.chart else [])[:10]]}

        parts = await asyncio.gather(stations(), daily(), releases(), chart(), return_exceptions=True)
        for p in parts:
            if isinstance(p, Exception):
                log.warning("музыка, главная: %r", p)
        st, dl, nr, ch = (None if isinstance(p, Exception) else p for p in parts)
        return {"stations": st or [], "daily": dl or [], "releases": nr or [], "chart": ch or {"title": "", "tracks": []}}

    async def collection(self, fresh: bool = False) -> dict:
        """Коллекция: «Мне нравится», свои плейлисты, альбомы и исполнители с отметкой «нравится»."""
        return await self._cached("collection", self._collection, fresh)

    async def _collection(self) -> dict:
        client = await self._client()
        self._likes = None                          # «нравится» могли поменять в приложении Яндекса
        likes = await self._load_likes(client)
        own, albums, artists = [], [], []
        with contextlib.suppress(Exception):
            for pl in await client.users_playlists_list():
                own.append({"kind": str(pl.kind), "uid": str(pl.owner.uid if pl.owner else pl.uid), "title": pl.title,
                            "count": pl.track_count, "cover": _pl_cover(pl)})
        with contextlib.suppress(Exception):
            for like in await client.users_likes_albums():
                a = like.album
                if a:
                    albums.append({"id": str(a.id), "title": a.title, "artist": _artists(a), "cover": cover(a.cover_uri),
                                   "year": a.year})
        with contextlib.suppress(Exception):
            for like in await client.users_likes_artists():
                a = like.artist
                if a:
                    artists.append({"id": str(a.id), "title": a.name,
                                    "cover": cover(getattr(a.cover, "uri", None) if a.cover else None)})
        return {"likes": len({x for x in likes if ":" not in x}), "own": own, "albums": albums, "artists": artists}

    async def open(self, kind: str, item_id: str = "", uid: str = "") -> dict:
        """Список треков плейлиста, альбома, исполнителя, «Мне нравится» или чарта — для экрана со списком."""
        client = await self._client()
        await self._load_likes(client)
        title, sub, pic = "", "", ""
        if kind == "album":
            album = await client.albums_with_tracks(item_id)
            title, sub, pic = album.title, " · ".join(str(x) for x in (_artists(album), album.year) if x), cover(album.cover_uri, "400x400")
            found = [t for volume in (album.volumes or []) for t in volume]
        elif kind == "playlist":
            pl = await client.users_playlists(item_id, uid or None)
            title, sub, pic = pl.title, getattr(pl, "description", "") or "", _pl_cover(pl).replace("200x200", "400x400")
            shorts = (pl.tracks or await pl.fetch_tracks_async())[:OPEN_MAX]
            found = await client.tracks([s.track_id for s in shorts])
        elif kind == "artist":
            info = await client.artists_brief_info(item_id)
            a = info.artist if info else None
            title = a.name if a else ""
            pic = cover(getattr(a.cover, "uri", None) if a and a.cover else None, "400x400")
            found = (await client.artists_tracks(item_id, page_size=100)).tracks
        elif kind in ("likes", "chart"):
            found = await self._raw_tracks(client, kind, item_id, uid, OPEN_MAX)
            title = "Мне нравится" if kind == "likes" else "Чарт"
        else:
            raise music.MusicError(f"не знаю, что открыть: «{kind}»")
        tracks = [self._tdict(t) for t in found if t is not None]
        return {"kind": kind, "id": item_id, "uid": uid, "title": title, "subtitle": sub, "cover": pic,
                "tracks": tracks}

    async def lyrics(self, ref: str) -> dict:
        """Текст песни, если он есть у Яндекса."""
        client = await self._client()
        try:
            ly = await client.tracks_lyrics(ref.split(":")[0])
            text = await ly.fetch_lyrics_async() if ly else ""
        except Exception as e:                       # у многих треков текста нет — Яндекс отвечает ошибкой
            log.info("музыка, текст %s: %r", ref, e)
            text = ""
        return {"ref": ref, "text": text or ""}

    # --- лайки и «Моя волна» --------------------------------------------------------------------
    async def _load_likes(self, client) -> set[str]:
        if self._likes is None:
            self._likes = set()
            with contextlib.suppress(Exception):
                likes = await client.users_likes_tracks()
                self._likes = {str(t.track_id).split(":")[0] for t in (likes.tracks if likes else [])}
        return self._likes

    async def like(self, ref: str, on: bool) -> bool:
        self._cache.pop("collection", None)
        client = await self._client()
        likes = await self._load_likes(client)
        tid = ref.split(":")[0]
        if on:
            await client.users_likes_tracks_add(ref)
            likes.add(tid)
            likes.add(ref)
        else:
            await client.users_likes_tracks_remove(ref)
            likes.discard(tid)
            likes.discard(ref)
        return on

    async def dislike(self, ref: str) -> str:
        """Не нравится: Яндекс не будет его предлагать, и сразу следующий трек."""
        client = await self._client()
        await client.users_dislikes_tracks_add(ref)
        if self.player.current and self.player.current.ref == ref:
            return self.player.control("next")
        return "Больше не предложу."

    async def set_wave(self, diversity: str, mood: str, language: str) -> str:
        if diversity not in DIVERSITY or mood not in MOOD or language not in LANGUAGE:
            raise music.MusicError("такой настройки волны нет")
        client = await self._client()
        await client.rotor_station_settings2(music.WAVE, mood_energy=mood, diversity=diversity, language=language)
        self.wave_settings = {"diversity": diversity, "mood": mood, "language": language}
        if self.now == "Моя волна" and self.player.active:       # волна уже играет — новая порция по новым настройкам
            return await self.play_query("моя волна", "Моя волна")
        return "Настройки волны сохранены."

    async def refresh_likes(self) -> None:
        with contextlib.suppress(Exception):
            await self._load_likes(await self._client())
