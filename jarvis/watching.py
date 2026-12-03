"""Что смотрим на телевизоре: история, где остановились, заметки в Obsidian, «продолжи сериал», новые серии,
новинки и рекомендации.

Телевизор (Android TV) раз в полминуты спрашиваем по ADB, что играет: `dumpsys media_session` отдаёт
приложение, состояние (играет / пауза), позицию и название. Сезон и серию берём из названия, а если там их
нет — с экрана плеера (uiautomator), пока стоит пауза. Каталог, новые серии и новинки — открытый API Иви
(тот же, что на сайте); выбор «что посмотреть» — дешёвая модель по истории и каталогу.
"""
from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from . import tv as tv_mod

log = logging.getLogger("jarvis.watching")

POLL = 30.0                  # как часто спрашиваем телевизор
NOTE_EVERY = 300.0           # заметку сериала во время просмотра обновляем не чаще
SCREEN_EVERY = 20.0          # снимок экрана ради сезона и серии — не чаще
# Плеер прячет панель с серией; эта кнопка на паузе показывает её, не трогая воспроизведение (проверено на Иви)
PLAY_BUTTONS = tv_mod.PLAY_BUTTONS
CONTINUE_AGAIN = tv_mod.CONTINUE_AGAIN
REVEAL = {"ru.ivi.client": "KEYCODE_DPAD_UP"}
TIME_RE = re.compile(r"\b(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\b")
NEW_EVERY = 6 * 3600.0       # проверка новых серий
SAME_SITTING = 6 * 3600.0    # тот же эпизод в пределах 6 часов — одна запись истории
IVI = "https://api.ivi.ru/mobileapi"
IVI_APP = "ru.ivi.client"
KINOPOISK = tv_mod.KINOPOISK
CATEGORY = {"movie": 14, "series": 15}
SKIP = frozenset({
    "com.android.bluetooth", "com.google.android.tvlauncher", "com.mitv.tvhome", "com.google.android.youtube.tv",
    "com.google.android.youtube.tvkids", "com.niklabs.pp", "com.xiaomi.mitv.tvplayer", "ru.yandex.music",
    "com.yandex.music", "com.spotify.tv.android", "com.google.android.katniss",
})
PLAYING = {"3": "playing", "4": "playing", "5": "playing", "6": "playing", "8": "playing", "2": "paused"}
SEASON_RE = re.compile(r"(\d{1,2})\s*[-–]?\s*(?:й\s+)?сезон|сезон\s*(\d{1,2})|\bs(\d{1,2})\s*e\d", re.I)
EPISODE_RE = re.compile(r"(\d{1,3})\s*[-–]?\s*(?:я\s+)?(?:серия|эпизод)|(?:серия|эпизод)\s*(\d{1,3})|\bs\d{1,2}\s*e(\d{1,3})", re.I)
META_RE = re.compile(r"^\s*(?:\d{4}|\d{1,2}\+)\s*(?:,|$)")       # «2025, Россия, Военные» — не название
MARKS_RE = re.compile(r"[\s,.:–—-]*(?:\d{1,2}\s*[-–]?\s*(?:й\s+)?сезон|сезон\s*\d{1,2}|\d{1,3}\s*[-–]?\s*(?:я\s+)?"
                      r"(?:серия|эпизод)|(?:серия|эпизод)\s*\d{1,3}|\bs\d{1,2}\s*e\d{1,3})[\s,.:–—-]*", re.I)
STATUS = {"watching": "смотрим", "finished": "досмотрели", "dropped": "бросили"}
KIND = {"series": "сериал", "movie": "фильм", "": "видео"}

TOOL = {
    "name": "watch",
    "description": (
        "Кино и сериалы на телевизоре: история просмотра и где остановились (ведётся сама, заметки — в Obsidian). "
        "action: continue — продолжить последний сериал или названный в query (откроет нужное приложение на ТВ и "
        "включит); where — на какой серии и минуте остановились (query — название, пусто — последнее); "
        "history — что смотрели недавно; now — что сейчас идёт; new — новинки (query: «фильмы» или «сериалы»); "
        "recommend — посоветовать, что посмотреть (query — пожелания: «комедию», «что-то старое», «на вечер»); "
        "remember — запомнить на потом (query — название); finished — отметить досмотренным (query); "
        "open — найти и включить на ТВ по точному названию (query): Иви, потом Кинопоиск, потом Lampa; "
        "suggest — когда названия нет, а есть актёр, режиссёр, жанр или описание («фильм с Ван Даммом», «что-то "
        "с Шварценеггером про космос»): подобрать 5 вариантов и спросить, какой включить (query — запрос словами)."
    ),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["continue", "where", "history", "now", "new", "recommend",
                                              "remember", "finished", "open", "suggest"]},
        "query": {"type": "string"},
    }, "required": ["action"]},
}


class WatchError(Exception):
    pass


# --- что играет --------------------------------------------------------------------------------------
@dataclass
class Session:
    package: str
    state: str           # playing / paused / ""
    position: float      # секунды на момент updated
    updated: float       # мс от загрузки телевизора
    speed: float
    fields: list[str]    # название, подзаголовок, описание — что отдал плеер


STATE_LINE = re.compile(r"state=PlaybackState \{state=(?:\w+\()?(\d+)\)?, position=(-?\d+).*?speed=(-?[\d.]+), updated=(\d+)")


def parse_sessions(text: str) -> list[Session]:
    out: list[Session] = []
    cur: Session | None = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("package="):
            cur = Session(s.split("=", 1)[1].strip(), "", 0.0, 0.0, 1.0, [])
            out.append(cur)
        elif cur is None:
            continue
        elif m := STATE_LINE.search(s):
            cur.state = PLAYING.get(m[1], "")
            cur.position, cur.speed, cur.updated = max(0, int(m[2])) / 1000, float(m[3]), float(m[4])
        elif s.startswith("metadata:") and "description=" in s:
            raw = s.split("description=", 1)[1]
            cur.fields = [f.strip() for f in raw.rsplit(", ", 2) if f.strip() and f.strip() != "null"]
    return out


def uptime_ms(text: str) -> float | None:
    m = re.match(r"\s*([\d.]+)\s+[\d.]+", text)
    return float(m[1]) * 1000 if m else None


def current(text: str) -> tuple[Session, float] | None:
    """Что сейчас играет (или на паузе) в приложении с кино и позиция в секундах прямо сейчас."""
    found = [s for s in parse_sessions(text) if s.state and s.package not in SKIP]
    if not found:
        return None
    s = next((x for x in found if x.state == "playing"), found[0])
    pos = s.position
    up = uptime_ms(text)
    if s.state == "playing" and up and s.updated:
        pos += max(0.0, (up - s.updated) / 1000 * (s.speed or 1.0))
    return s, pos


def _num(m: re.Match | None) -> int | None:
    return int(next(g for g in m.groups() if g)) if m else None


SE_RE = re.compile(r"\bs(\d{1,2})\s*e(\d{1,3})", re.I)


def episode_of(*texts: str) -> tuple[int | None, int | None]:
    season = episode = None
    for t in texts:
        t = t or ""
        if m := SE_RE.search(t):
            season, episode = season or int(m[1]), episode or int(m[2])
        season = season or _num(SEASON_RE.search(t))
        # номер сезона рядом со словом «серия» («Сезон 1 Серия 4») — не номер серии: сезон сначала убираем
        episode = episode or _num(EPISODE_RE.search(SEASON_RE.sub(" ", t)))
    return season, episode


def describe(fields: list[str], screen: str = "") -> dict:
    """Название, сезон, серия и название серии из того, что отдал плеер (и надписей экрана)."""
    season, episode = episode_of(*fields, screen)
    names = []
    for f in fields:
        if META_RE.match(f):
            continue
        clean = MARKS_RE.sub(" ", f).strip(" ,.:–—-")
        if clean and clean not in names:
            names.append(clean)
    return {"title": names[0] if names else "", "episode_title": names[1] if len(names) > 1 else "",
            "season": season, "episode": episode}


def duration_of(screen: str, position: float) -> float | None:
    """Длительность с панели плеера: самое длинное время на экране, если оно больше позиции («02:28 … 46:12»)."""
    times = [int(h or 0) * 3600 + int(m) * 60 + int(sec) for h, m, sec in TIME_RE.findall(screen or "")]
    longest = max(times, default=0)
    return float(longest) if longest > position + 5 else None


def key_of(title: str) -> str:
    return re.sub(r"[^\w]+", " ", title.lower().replace("ё", "е")).strip()


def hms(sec: float | None) -> str:
    s = int(sec or 0)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def where_text(show: dict) -> str:
    parts = []
    if show.get("season"):
        parts.append(f"{show['season']} сезон")
    if show.get("episode"):
        parts.append(f"{show['episode']} серия")
    if show.get("position"):
        parts.append(f"на {hms(show['position'])}" + (f" из {hms(show['duration'])}" if show.get("duration") else ""))
    return ", ".join(parts) or "место не запомнилось"


def safe_name(title: str) -> str:
    return re.sub(r'[\\/:*?"<>|#^\[\]]+', " ", title).strip()[:100] or "Без названия"


# --- каталог Иви -------------------------------------------------------------------------------------
def ivi_item(x: dict) -> dict:
    seasons = [s for s in (x.get("seasons") or []) if s.get("number") is not None]
    last = max(seasons, key=lambda s: s["number"]) if seasons else None
    years = x.get("years") or ([x["year"]] if x.get("year") else [])
    poster = next((p.get("url") for p in (x.get("posters") or []) if p.get("url")), "")
    return {
        "ivi_id": int(x["id"]), "title": str(x.get("title") or ""), "kind": "series" if x.get("object_type") == "compilation" else "movie",
        "year": max(years) if years else None, "rating": x.get("ivi_rating_10") or None, "poster": poster,
        "about": " ".join(str(x.get("synopsis") or x.get("short_description") or "").split())[:240],
        "last": [last["number"], last.get("max_episode") or 0] if last else None,
        "url": f"https://www.ivi.ru/watch/{x.get('hru') or x['id']}",
        "orig": str(x.get("orig_title") or ""),
    }


class Ivi:
    def __init__(self, client: httpx.AsyncClient | None = None):
        self.client = client or httpx.AsyncClient(timeout=15)

    async def _get(self, path: str, **params) -> list[dict]:
        try:
            r = await self.client.get(f"{IVI}/{path}", params={**params, "app_version": "870"})
            r.raise_for_status()
            return [x for x in ((r.json() or {}).get("result") or []) if isinstance(x, dict) and x.get("id")]
        except (httpx.HTTPError, ValueError) as e:
            raise WatchError(f"Иви не ответил: {type(e).__name__}") from e

    async def search(self, query: str, n: int = 6) -> list[dict]:
        found = await self._get("search/v7/", query=query[:100], **{"from": "0", "to": str(n - 1)})
        return [ivi_item(x) for x in found if x.get("object_type") in ("video", "compilation")]

    async def find(self, title: str) -> dict | None:
        """Лучшее совпадение по названию (а не первое попавшееся)."""
        found = await self.search(title)
        if not found:
            return None
        want = key_of(title)
        return max(found, key=lambda x: difflib.SequenceMatcher(None, want, key_of(x["title"])).ratio()
                   + (0.01 if x["kind"] == "series" else 0))

    async def catalog(self, kind: str, sort: str = "new", n: int = 30) -> list[dict]:
        found = await self._get("catalogue/v7/", category=str(CATEGORY[kind]), sort=sort, **{"from": "0", "to": str(n - 1)})
        return [ivi_item(x) for x in found]


# --- журнал просмотра ---------------------------------------------------------------------------------
class Watching:
    def __init__(self, store, vault: Path, television: tv_mod.TV | None, ask=None, notify=None, publish=None,
                 ivi: Ivi | None = None, clock=time.time, data: Path | None = None):
        self.db = store.db
        self.vault, self.tv, self.ask, self.notify, self.publish = vault, television, ask, notify, publish
        self.ivi, self.clock = ivi or Ivi(), clock
        self.data = data
        self.now: dict | None = None
        self.recs: dict = {"ts": 0, "wish": "", "items": []}
        self._polled = self._screened = self._new_checked = 0.0
        self._pause_read = False        # на этой паузе панель плеера уже читали
        self._noted: dict[str, float] = {}
        self._jobs: set[asyncio.Task] = set()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS watch_shows(
                key TEXT PRIMARY KEY, title TEXT NOT NULL, app TEXT, package TEXT, kind TEXT DEFAULT '',
                season INTEGER, episode INTEGER, episode_title TEXT DEFAULT '', position REAL DEFAULT 0,
                watched REAL DEFAULT 0, started REAL, updated REAL, status TEXT DEFAULT 'watching',
                ivi_id INTEGER, poster TEXT DEFAULT '', url TEXT DEFAULT '', last TEXT DEFAULT '', duration REAL);
            CREATE TABLE IF NOT EXISTS watch_log(
                id INTEGER PRIMARY KEY, ts REAL NOT NULL, started REAL NOT NULL, key TEXT NOT NULL,
                season INTEGER, episode INTEGER, seconds REAL DEFAULT 0, position REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS watch_list(
                key TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT DEFAULT '', ivi_id INTEGER,
                poster TEXT DEFAULT '', url TEXT DEFAULT '', about TEXT DEFAULT '', added REAL);
        """)
        with contextlib.suppress(Exception):        # база до появления длительности
            self.db.execute("ALTER TABLE watch_shows ADD COLUMN duration REAL")
        if self.data and self.data.exists():
            with contextlib.suppress(OSError, ValueError):
                self.recs = json.loads(self.data.read_text())

    @property
    def enabled(self) -> bool:
        return bool(self.tv and self.tv.adb)

    def _spawn(self, coro) -> None:
        job = asyncio.get_running_loop().create_task(coro)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    # --- чтение базы ---
    def shows(self, status: str | None = None, limit: int = 50) -> list[dict]:
        q = "SELECT * FROM watch_shows" + (" WHERE status=?" if status else "") + " ORDER BY updated DESC LIMIT ?"
        cur = self.db.execute(q, (status, limit) if status else (limit,))
        cols = [c[0] for c in cur.description]
        out = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
        for s in out:
            s["last"] = json.loads(s["last"]) if s.get("last") else None
        return out

    def show(self, key: str) -> dict | None:
        return next((s for s in self.shows(limit=1000) if s["key"] == key), None)

    def history(self, limit: int = 40) -> list[dict]:
        rows = self.db.execute(
            "SELECT l.ts, l.started, l.key, l.season, l.episode, l.seconds, l.position, s.title, s.app, s.kind "
            "FROM watch_log l LEFT JOIN watch_shows s ON s.key=l.key ORDER BY l.ts DESC LIMIT ?", (limit,)).fetchall()
        cols = ["ts", "started", "key", "season", "episode", "seconds", "position", "title", "app", "kind"]
        return [dict(zip(cols, r, strict=True)) for r in rows]

    def watchlist(self) -> list[dict]:
        cur = self.db.execute("SELECT * FROM watch_list ORDER BY added DESC")
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]

    def find(self, query: str = "", series_first: bool = True) -> dict | None:
        shows = [s for s in self.shows(limit=500) if s["status"] != "dropped"]
        if not query.strip():
            pool = [s for s in shows if s["status"] == "watching"] or shows
            if series_first:
                pool = [s for s in pool if s["kind"] == "series"] or pool
            return pool[0] if pool else None
        want = key_of(query)
        best = max(shows, default=None, key=lambda s: (want in s["key"]) + difflib.SequenceMatcher(None, want, s["key"]).ratio())
        if best and (want in best["key"] or difflib.SequenceMatcher(None, want, best["key"]).ratio() > 0.6):
            return best
        return None

    def state(self) -> dict:
        return {"enabled": self.enabled, "now": self.now, "shows": self.shows(limit=60), "history": self.history(30),
                "list": self.watchlist(), "recs": self.recs}

    # --- опрос телевизора ---
    async def tick(self) -> None:
        now = self.clock()
        if self.enabled and now - self._polled >= POLL:
            self._polled = now
            with contextlib.suppress(Exception):
                await self.poll()
        if now - self._new_checked >= NEW_EVERY:
            self._new_checked = now
            self._spawn(self.check_new())

    async def poll(self) -> dict | None:
        try:
            out = await self.tv.adb.shell("cat /proc/uptime; dumpsys media_session", check=False, timeout=12)
        except tv_mod.TVError:
            out = ""
        cur = current(out)
        if cur is None:
            await self._stopped()
            return None
        sess, pos = cur
        info = describe(sess.fields)
        now = self.clock()
        info["duration"] = None
        if sess.state != "paused":
            self._pause_read = False
        elif info["title"] and not self._pause_read and now - self._screened >= SCREEN_EVERY:
            # на паузе — один раз прочитать панель плеера: сезон, серия, длительность
            self._pause_read, self._screened = True, now
            with contextlib.suppress(tv_mod.TVError):
                if not await self._in_front(sess.package):
                    raise tv_mod.TVError("на экране другое приложение")   # чужой экран — чужая длительность
                screen = await self.tv.adb.screen_text()
                if not episode_of(screen)[1] and sess.package in REVEAL:
                    await self.tv.adb.keys(REVEAL[sess.package])
                    await asyncio.sleep(1.2)
                    screen = await self.tv.adb.screen_text()
                found = describe(sess.fields, screen)
                info = {**info, **{k: found[k] for k in ("season", "episode") if found[k]},
                        "duration": duration_of(screen, pos)}
        app = tv_mod.app_title(sess.package)
        if not info["title"]:
            self.now = {"app": app, "package": sess.package, "state": sess.state, "position": pos, "title": "", "key": ""}
            return self.now
        show = self.record(info, sess.package, app, pos, sess.state)
        self.now = {"app": app, "package": sess.package, "state": sess.state, "position": pos,
                    "title": show["title"], "key": show["key"], "season": show["season"], "episode": show["episode"],
                    "poster": show["poster"], "kind": show["kind"]}
        return self.now

    async def _stopped(self) -> None:
        if self.now and self.now.get("key"):
            key = self.now["key"]
            self.now = None
            self.write_notes(key)
            if self.publish:
                with contextlib.suppress(Exception):
                    await self.publish({"type": "watch", "state": "stopped", "key": key})
        self.now = None

    def record(self, info: dict, package: str, app: str, pos: float, state: str) -> dict:
        """Запомнить, что и где идёт: карточка сериала, строка истории, время просмотра."""
        now = self.clock()
        key = key_of(info["title"])
        old = self.show(key)
        prev_now = self.now if self.now and self.now.get("key") == key else None
        delta = min(now - self._polled_prev, 2 * POLL) if prev_now and prev_now["state"] == "playing" else 0.0
        self._polled_prev = now
        season = info["season"] or (old or {}).get("season")
        same_season = not info["season"] or info["season"] == (old or {}).get("season")
        episode = info["episode"] or ((old or {}).get("episode") if same_season else None)
        kind = "series" if (season or episode) else (old or {}).get("kind") or ""
        if old is None:
            self.db.execute(
                "INSERT INTO watch_shows(key,title,app,package,kind,season,episode,episode_title,position,watched,started,updated,status,duration) "
                "VALUES(?,?,?,?,?,?,?,?,?,0,?,?,'watching',?)",
                (key, info["title"], app, package, kind, season, episode, info["episode_title"], pos, now, now, info.get("duration")))
            self._spawn(self.enrich(key, info["title"]))
        else:
            changed_ep = (season, episode) != (old["season"], old["episode"])
            self.db.execute(
                "UPDATE watch_shows SET app=?, package=?, kind=?, season=?, episode=?, episode_title=?, position=?, "
                "watched=watched+?, updated=?, status=CASE WHEN status='finished' AND ? THEN 'watching' ELSE status END, "
                "duration=? WHERE key=?",
                (app, package, kind or old["kind"], season, episode, info["episode_title"] or ("" if changed_ep else old["episode_title"]),
                 pos, delta, now, int(changed_ep),
                 info.get("duration") or (None if changed_ep else old.get("duration")), key))
        last = self.db.execute("SELECT id, ts, season, episode FROM watch_log WHERE key=? ORDER BY ts DESC LIMIT 1", (key,)).fetchone()
        if last and (last[2], last[3]) == (season, episode) and now - last[1] < SAME_SITTING:
            self.db.execute("UPDATE watch_log SET ts=?, seconds=seconds+?, position=? WHERE id=?", (now, delta, pos, last[0]))
        else:
            self.db.execute("INSERT INTO watch_log(ts, started, key, season, episode, seconds, position) VALUES(?,?,?,?,?,0,?)",
                            (now, now, key, season, episode, pos))
            self._noted.pop(key, None)        # новая серия — заметка сразу
        self.db.commit()
        if now - self._noted.get(key, 0) >= NOTE_EVERY or (prev_now and prev_now["state"] != state):
            self._noted[key] = now
            self.write_notes(key)
        return self.show(key)

    _polled_prev = 0.0

    async def enrich(self, key: str, title: str) -> None:
        """Найти в Иви: обложка, сериал или фильм, сколько вышло серий, ссылка."""
        with contextlib.suppress(WatchError):
            hit = await self.ivi.find(title)
            if hit and difflib.SequenceMatcher(None, key, key_of(hit["title"])).ratio() > 0.7:
                self.db.execute("UPDATE watch_shows SET ivi_id=?, poster=?, url=?, kind=CASE WHEN kind='' THEN ? ELSE kind END, "
                                "last=? WHERE key=?", (hit["ivi_id"], hit["poster"], hit["url"], hit["kind"],
                                                       json.dumps(hit["last"]) if hit["last"] else "", key))
                self.db.commit()
                self.write_notes(key)

    # --- новые серии ---
    async def check_new(self) -> list[str]:
        """Вышла ли новая серия у того, что смотрим. Сообщаем один раз на каждую новую серию."""
        said = []
        for s in self.shows("watching", limit=100):
            if s["kind"] != "series" or not s["ivi_id"]:
                continue
            try:
                hit = await self.ivi.find(s["title"])
            except WatchError:
                return said
            if not hit or hit["ivi_id"] != s["ivi_id"] or not hit["last"]:
                continue
            was = s["last"]
            self.db.execute("UPDATE watch_shows SET last=?, poster=CASE WHEN poster='' THEN ? ELSE poster END WHERE key=?",
                            (json.dumps(hit["last"]), hit["poster"], s["key"]))
            self.db.commit()
            if was and tuple(hit["last"]) > tuple(was):
                ns, ne = hit["last"]
                text = f"Вышла новая серия «{s['title']}»: {ns} сезон, {ne} серия. Остановились: {where_text(s)}."
                said.append(text)
                if self.notify:
                    with contextlib.suppress(Exception):
                        await self.notify(text)
                self.write_notes(s["key"])
        return said

    # --- продолжить на телевизоре ---
    async def resume(self, query: str = "") -> str:
        show = self.find(query)
        if show is None:
            raise WatchError(f"в истории нет «{query}»" if query.strip() else "история просмотра пока пустая — "
                             "продолжать нечего. Она начнёт вестись, как только что-нибудь включите на телевизоре")
        if not self.enabled:
            raise WatchError("телевизор не подключён по ADB (настройка «Адрес телевизора для ADB»)")
        with contextlib.suppress(tv_mod.TVError, Exception):
            await self.tv.call({"action": "power_on"})
        where = where_text(show)
        if show["package"] == IVI_APP or (not show["package"] and show["ivi_id"]):
            url = await self.ivi_url(show["ivi_id"], show["title"], show["url"])
            if url:
                await self.tv.adb.shell("am", "start", "-a", "android.intent.action.VIEW", "-d", url, "-p", IVI_APP)
                self._spawn(self._press_play(IVI_APP))
                return f"Продолжаю «{show['title']}» в Иви: {where}."
        if show["package"] == KINOPOISK:
            self._spawn(self._kinopoisk(show["title"]))
            return f"Открываю «{show['title']}» в Кинопоиске, через полминуты включится: {where}."
        if show["package"]:
            await self.tv.adb.launch(show["package"])
            return (f"Открыл {show['app']}. «{show['title']}» — {where}: выберите в «Продолжить просмотр», "
                    "сам это приложение листать пока не умею.")
        raise WatchError(f"не знаю, где включить «{show['title']}»")

    async def _in_front(self, package: str) -> bool:
        out = await self.tv.adb.shell("dumpsys activity activities | grep -m1 topResumedActivity", check=False)
        return f" {package}/" in out

    async def _press_play(self, package: str, wait: float = 25.0) -> None:
        """Карточка открылась: выбрать профиль, если спросят, довести фокус до «Продолжить» и нажать.
        «Смотреть сначала» не трогаем; «Смотреть» — только если продолжать нечего."""
        try:
            label = await self.tv.press_button(PLAY_BUTTONS, wait=wait)
            log.info("просмотр: в %s нажата «%s»", package, label)
            # Иви после карточки ещё спрашивает «Продолжить смотреть с 17:17?» — жмём «Продолжить» и там
            with contextlib.suppress(tv_mod.TVError):
                again = await self.tv.press_button(CONTINUE_AGAIN, wait=8.0, moves=4)
                log.info("просмотр: в %s нажата и «%s»", package, again)
            with contextlib.suppress(tv_mod.TVError):
                await self.tv.press_button(tv_mod.SKIP_PROMO, wait=10.0, moves=4, name="Пропустить")
        except tv_mod.TVError as e:
            log.info("просмотр: %s — %s", package, e)
            if self.notify is not None:
                with contextlib.suppress(Exception):
                    await self.notify(f"Не смог нажать «Продолжить» на телевизоре: {e}. Нажмите OK на пульте.")

    async def _kinopoisk(self, title: str) -> None:
        with contextlib.suppress(tv_mod.TVError):
            await self.tv.search_kinopoisk(title)
            await self._press_play(KINOPOISK, wait=15)

    async def ivi_url(self, ivi_id: int | None, title: str = "", known: str = "") -> str:
        """Ссылка на карточку для приложения Иви. Только по имени (/watch/trigger): числовую (/watch/12041)
        приложение у сериалов не открывает — показывает «Что-то пошло не так»."""
        if known and not known.rstrip("/").rsplit("/", 1)[-1].isdigit():
            return known
        pools = [self.shows(limit=1000), self.watchlist(), self.recs.get("items", [])]
        for item in (i for pool in pools for i in pool):
            u = item.get("url") or ""
            if ivi_id and item.get("ivi_id") == ivi_id and u and not u.rstrip("/").rsplit("/", 1)[-1].isdigit():
                return u
        if title:
            with contextlib.suppress(WatchError):
                hit = await self.ivi.find(title)
                if hit and (not ivi_id or hit["ivi_id"] == ivi_id):
                    return hit["url"]
        return f"https://www.ivi.ru/watch/{int(ivi_id)}" if ivi_id else ""

    async def open_ivi(self, query: str = "", ivi_id: int | None = None) -> str:
        if not self.enabled:
            raise WatchError("телевизор не подключён по ADB")
        title = query
        if not ivi_id:
            hit = await self.ivi.find(query)
            if not hit:
                raise WatchError(f"в Иви не нашлось «{query}»")
            ivi_id, title = hit["ivi_id"], hit["title"]
        url = await self.ivi_url(ivi_id, title)
        with contextlib.suppress(Exception):
            await self.tv.call({"action": "power_on"})
        await self.tv.adb.shell("am", "start", "-a", "android.intent.action.VIEW", "-d", url, "-p", IVI_APP)
        self._spawn(self._press_play(IVI_APP))
        return f"Включаю «{title}» в Иви."

    # --- списки ---
    def set_status(self, key: str, status: str) -> dict:
        if status not in STATUS:
            raise WatchError("статус: watching, finished или dropped")
        if not self.db.execute("UPDATE watch_shows SET status=? WHERE key=?", (status, key)).rowcount:
            raise WatchError("нет такого в истории")
        self.db.commit()
        self.write_notes(key)
        return self.show(key)

    def forget(self, key: str) -> None:
        self.db.execute("DELETE FROM watch_shows WHERE key=?", (key,))
        self.db.execute("DELETE FROM watch_log WHERE key=?", (key,))
        self.db.commit()
        self.write_index()

    async def remember(self, title: str, item: dict | None = None) -> dict:
        title = " ".join(title.split())[:120]
        if not title and not item:
            raise WatchError("что запомнить: нужно название")
        if item is None:
            with contextlib.suppress(WatchError):
                item = await self.ivi.find(title)
        it = item or {}
        name = it.get("title") or title
        self.db.execute("INSERT OR REPLACE INTO watch_list(key,title,kind,ivi_id,poster,url,about,added) VALUES(?,?,?,?,?,?,?,?)",
                        (key_of(name), name, it.get("kind", ""), it.get("ivi_id"), it.get("poster", ""), it.get("url", ""),
                         it.get("about", ""), self.clock()))
        self.db.commit()
        self.write_index()
        return {"key": key_of(name), "title": name, **{k: it.get(k) for k in ("kind", "ivi_id", "poster", "url")}}

    def unremember(self, key: str) -> None:
        self.db.execute("DELETE FROM watch_list WHERE key=?", (key,))
        self.db.commit()
        self.write_index()

    # --- новинки и рекомендации ---
    async def novelties(self, kind: str = "") -> list[dict]:
        kinds = [kind] if kind in CATEGORY else list(CATEGORY)
        seen = {s["key"] for s in self.shows(limit=1000)}
        out = []
        for k in kinds:
            for it in await self.ivi.catalog(k, "new", 30):
                if key_of(it["title"]) not in seen and (it["rating"] or 0) >= 6.5:
                    out.append(it)
        return sorted(out, key=lambda x: -(x["rating"] or 0))[:24]

    async def suggest(self, query: str) -> list[dict]:
        """Фильмы по актёру, режиссёру или описанию: модель называет известные, Иви — есть ли у него."""
        if self.ask is None:
            raise WatchError("подбор недоступен: нет модели")
        q = " ".join(query.split())[:200]
        if not q:
            raise WatchError("что подобрать: назовите актёра, жанр или о чём фильм")
        raw = await self.ask(
            f"Запрос: «{q}». Назови 5 самых известных фильмов или сериалов, которые точно подходят под запрос "
            "(если назван актёр — где он в главной роли). Только реально существующие, с русским названием проката "
            'и годом. Ответь только JSON-массивом: [{"title": "Кровавый спорт", "year": 1988}]')
        m = re.search(r"\[.*\]", raw or "", re.S)
        try:
            picks = json.loads(m[0]) if m else []
        except ValueError:
            picks = []
        out = []
        for p in picks[:5]:
            if not isinstance(p, dict) or not str(p.get("title", "")).strip():
                continue
            title = " ".join(str(p["title"]).split())[:120]
            year = int(p["year"]) if str(p.get("year", "")).isdigit() else None
            item = {"title": title, "year": year, "ivi_id": None}
            with contextlib.suppress(WatchError):
                hit = await self.ivi.find(title)
                if hit and key_of(hit["title"]) == key_of(title) and (not year or not hit.get("year")
                                                                       or abs(hit["year"] - year) <= 1):
                    item["ivi_id"] = hit["ivi_id"]
            out.append(item)
        return out

    async def recommend(self, wish: str = "") -> dict:
        """Подобрать, что посмотреть: история и пожелание → модель выбирает из каталога Иви (новое и популярное)
        и может предложить старое, которого там нет в первых строках, — его ищем в Иви по названию."""
        if self.ask is None:
            raise WatchError("рекомендации недоступны: нет модели")
        pool: dict[int, dict] = {}
        for k in CATEGORY:
            for sort in ("new", "pop"):
                with contextlib.suppress(WatchError):
                    for it in await self.ivi.catalog(k, sort, 30):
                        pool.setdefault(it["ivi_id"], it)
        seen = self.shows(limit=80)
        seen_keys = {s["key"] for s in seen}
        cands = [it for it in pool.values() if key_of(it["title"]) not in seen_keys]
        lines = [f"{it['ivi_id']} | {KIND[it['kind']]} | {it['title']}" + (f" / {it['orig']}" if it.get("orig") else "")
                 + f" ({it['year'] or '?'}) | {it['rating'] or '-'} | {it['about'][:160]}"
                 for it in cands]
        hist = [f"{s['title']} — {KIND.get(s['kind'], '')}, {STATUS.get(s['status'], '')}" for s in seen[:40]] or ["(пусто)"]
        wants = [w["title"] for w in self.watchlist()[:20]]
        prompt = (
            "Ты подбираешь фильмы и сериалы для семьи на вечер. Что уже смотрели:\n" + "\n".join(hist)
            + ("\nОтложили на потом: " + ", ".join(wants) if wants else "")
            + f"\nПожелание: {wish or 'нет, на твой вкус по истории'}\n\n"
            "Каталог Иви сейчас (id | тип | название (год) | рейтинг | о чём):\n" + "\n".join(lines[:120])
            + "\n\nВыбери 6–8 вариантов: в основном из каталога (по id), и до 3 хороших старых, которых в каталоге нет "
            "(по точному русскому названию и году). Не предлагай уже просмотренное. Объяснение «почему» пиши только по "
            "строке каталога «о чём» — похожие названия бывают у совсем разных фильмов («Настоящие детективы» — не "
            "«Настоящий детектив»). Ответь только JSON-массивом: "
            '[{"id": 123, "why": "почему подходит, 1 фраза"}, {"title": "Название", "year": 1999, "why": "..."}]'
        )
        raw = await self.ask(prompt)
        m = re.search(r"\[.*\]", raw, re.S)
        try:
            picks = json.loads(m[0]) if m else []
        except ValueError:
            picks = []
        items = []
        for p in picks[:10]:
            if not isinstance(p, dict):
                continue
            it = pool.get(int(p["id"])) if str(p.get("id", "")).isdigit() else None
            if it is None and p.get("title"):
                with contextlib.suppress(WatchError):
                    it = await self.ivi.find(str(p["title"]))
                year = p.get("year")
                if it and (key_of(it["title"]) != key_of(str(p["title"]))
                           or (isinstance(year, int) and it["year"] and abs(it["year"] - year) > 1)):
                    it = None          # Иви нашёл другое с похожим названием — ссылку не даём
                it = it or {"ivi_id": None, "title": str(p["title"]), "kind": "", "year": p.get("year"), "rating": None,
                            "poster": "", "about": "", "last": None, "url": ""}
            if it and key_of(it["title"]) not in seen_keys:
                items.append({**it, "why": str(p.get("why") or "")[:200]})
        self.recs = {"ts": self.clock(), "wish": wish, "items": items}
        if self.data:
            with contextlib.suppress(OSError):
                self.data.write_text(json.dumps(self.recs, ensure_ascii=False))
        self.write_index()
        return self.recs

    # --- Obsidian ---
    @property
    def folder(self) -> Path:
        return self.vault / "20_Areas" / "Кино"

    def note_path(self, show: dict) -> Path:
        return self.folder / ("Сериалы" if show["kind"] == "series" else "Фильмы") / f"{safe_name(show['title'])}.md"

    def write_notes(self, key: str) -> None:
        with contextlib.suppress(OSError):
            show = self.show(key)
            if show:
                self._write_show(show)
            self.write_index()

    def _write_show(self, s: dict) -> None:
        path = self.note_path(s)
        for other in (self.folder / "Сериалы", self.folder / "Фильмы"):     # стал сериалом — старую заметку прочь
            old = other / path.name
            if old != path and old.exists() and "<!-- jarvis:start -->" in old.read_text():
                tail = old.read_text().split("<!-- jarvis:end -->", 1)[-1]
                old.unlink()
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("<!-- jarvis:end -->" + tail)
        upd = datetime.fromtimestamp(s["updated"] or self.clock())
        front = ["---", f"тип: {KIND.get(s['kind'], 'видео')}", f"приложение: {s['app'] or ''}"]
        if s["season"]:
            front.append(f"сезон: {s['season']}")
        if s["episode"]:
            front.append(f"серия: {s['episode']}")
        front += [f'остановились: "{hms(s["position"])}"', f"статус: {STATUS.get(s['status'], s['status'])}",
                  f"обновлено: {upd:%Y-%m-%d %H:%M}"]
        if s["url"]:
            front.append(f"иви: {s['url']}")
        front += ["теги: [кино]", "---"]
        body = [f"# {s['title']}", "<!-- jarvis:start -->"]
        if s["poster"]:
            body.append(f"![]({s['poster']})")
        body.append(f"**Где остановились:** {where_text(s)}"
                    + (f" — «{s['episode_title']}»" if s["episode_title"] else "") + f" · {s['app']} · {upd:%d.%m %H:%M}")
        if s["last"]:
            body.append(f"**Вышло:** {s['last'][0]} сезон, {s['last'][1]} серий")
        body.append(f"**Всего посмотрели:** {round((s['watched'] or 0) / 60)} мин")
        rows = self.db.execute("SELECT started, ts, season, episode, seconds, position FROM watch_log WHERE key=? ORDER BY ts DESC LIMIT 60",
                               (s["key"],)).fetchall()
        if rows:
            body.append("## История")
            for started, ts, season, episode, sec, pos in rows:
                what = where_text({"season": season, "episode": episode, "position": pos})
                body.append(f"- {datetime.fromtimestamp(started):%Y-%m-%d %H:%M} — {what} ({round((sec or 0) / 60)} мин)")
        body.append("<!-- jarvis:end -->")
        tail = "\n\n## Мои заметки\n"
        if path.exists():
            text = path.read_text()
            if "<!-- jarvis:end -->" in text:
                tail = text.split("<!-- jarvis:end -->", 1)[1]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(front) + "\n" + "\n".join(body) + tail)

    def write_index(self) -> None:
        with contextlib.suppress(OSError):
            self.folder.mkdir(parents=True, exist_ok=True)
            shows = self.shows(limit=300)
            out = ["---", "теги: [кино]", "---", "# Кино и сериалы",
                   "_Ведёт Jarvis: что смотрим на телевизоре и где остановились. Свои заметки пишите в заметках сериалов "
                   "ниже строки «Мои заметки» — их не трогаю._", ""]

            def link(s):
                return f"[[{self.note_path(s).relative_to(self.folder).with_suffix('').as_posix()}|{s['title']}]]"

            for status, head in (("watching", "Смотрим"), ("finished", "Досмотрели"), ("dropped", "Бросили")):
                part = [s for s in shows if s["status"] == status]
                if not part:
                    continue
                out += [f"## {head}", "| Что | Где остановились | Приложение | Когда |", "|---|---|---|---|"]
                for s in part:
                    new = (f" · вышло до {s['last'][0]}×{s['last'][1]}" if s["last"] and s["kind"] == "series" else "")
                    out.append(f"| {link(s)} | {where_text(s)}{new} | {s['app'] or ''} | "
                               f"{datetime.fromtimestamp(s['updated'] or 0):%d.%m %H:%M} |")
                out.append("")
            wl = self.watchlist()
            if wl:
                out.append("## Хочу посмотреть")
                out += [f"- {w['title']}" + (f" — [Иви]({w['url']})" if w["url"] else "") for w in wl]
                out.append("")
            if self.recs.get("items"):
                out.append(f"## Советую ({datetime.fromtimestamp(self.recs['ts']):%d.%m}"
                           + (f", «{self.recs['wish']}»" if self.recs.get("wish") else "") + ")")
                for it in self.recs["items"]:
                    meta = ", ".join(str(x) for x in (KIND.get(it.get("kind", ""), ""), it.get("year"),
                                                      f"★ {it['rating']}" if it.get("rating") else "") if x)
                    title = f"[{it['title']}]({it['url']})" if it.get("url") else it["title"]
                    out.append(f"- {title} ({meta}) — {it.get('why', '')}")
                out.append("")
            (self.folder / "Кино.md").write_text("\n".join(out))

    # --- голосом и в чате ---
    async def call(self, args: dict) -> str:
        action = str(args.get("action") or "")
        q = " ".join(str(args.get("query") or "").split())[:120]
        if action == "continue":
            return await self.resume(q)
        if action == "where":
            s = self.find(q)
            if not s:
                return f"«{q}» в истории нет." if q else "История просмотра пока пустая."
            return f"«{s['title']}»: остановились — {where_text(s)}, {s['app']}."
        if action == "now":
            n = self.now or (await self.poll() if self.enabled else None)
            if not n:
                return "Сейчас на телевизоре ничего не играет."
            what = f"«{n['title']}»" if n.get("title") else "что-то"
            return f"{'Идёт' if n['state'] == 'playing' else 'На паузе'} {what} в {n['app']}" + (
                f", {where_text(n)}." if n.get("title") else ".")
        if action == "history":
            shows = self.shows(limit=6)
            if not shows:
                return "История просмотра пока пустая."
            return "Недавно смотрели: " + "; ".join(f"«{s['title']}» — {where_text(s)}" for s in shows) + "."
        if action == "new":
            kind = "movie" if "фильм" in q.lower() else "series" if "сериал" in q.lower() else ""
            items = await self.novelties(kind)
            if not items:
                return "Новинок с хорошим рейтингом сейчас нет."
            return "Новинки в Иви: " + "; ".join(f"«{i['title']}» ({KIND[i['kind']]}, ★ {i['rating']})" for i in items[:6]) + "."
        if action == "recommend":
            recs = await self.recommend(q)
            if not recs["items"]:
                return "Не смог подобрать, попробуйте ещё раз."
            return "Советую: " + "; ".join(f"«{i['title']}» — {i['why']}" for i in recs["items"][:5]) + \
                " Список — в приложении на вкладке «Кино» и в Obsidian."
        if action == "remember":
            it = await self.remember(q)
            return f"Запомнил: «{it['title']}» — в списке «Хочу посмотреть»."
        if action == "finished":
            s = self.find(q)
            if not s:
                return "Не нашёл, что отметить."
            self.set_status(s["key"], "finished")
            return f"Отметил «{s['title']}» досмотренным."
        if action == "open":
            if self.tv is None:
                raise WatchError("телевизор не подключён")
            return await self.tv.call({"action": "search", "query": q})
        if action == "suggest":
            items = await self.suggest(q)
            if not items:
                return f"Не смог подобрать варианты для «{q}». Назовите фильм."
            listed = "; ".join(f"{i + 1}) «{it['title']}»" + (f", {it['year']}" if it.get("year") else "")
                               + (" — есть в Иви" if it.get("ivi_id") else "") for i, it in enumerate(items))
            return f"Варианты: {listed}. Какой включить?"
        raise WatchError(f"неизвестное действие: {action}")
