"""Lampa и Qino на телевизоре: найти фильм или сериал и сразу включить, без экранной клавиатуры.

Qino отдаёт системе Android TV свои результаты поиска (ContentProvider голосового поиска): по запросу
получаем точные названия, годы и ссылки `qino://show_screen?...` на карточки. Ссылку Qino принимает,
только когда уже запущен; на карточке фокус сразу на «Смотреть».

Lampa — веб-приложение в WebView, кнопок на экране для uiautomator в нём нет, а набор кнопок карточки
зависит от фильма («MODS's», «Смотреть на Кинопоиске» …). Поэтому карточку не открываем вовсе: номер
фильма в TMDB берём из Wikidata (бесплатно, без ключа) и через «продолжить просмотр» (extra continueWatch
c lampaActivity) открываем сразу экран онлайн-источников MODS's — список озвучек или серий, фокус на
первой строке. OK — и приложение спрашивает плеер (MX Player и др.): ещё OK.
"""
from __future__ import annotations

import json
import re
import shlex

import httpx

QINO = "kz.tele2.tv"
QINO_ACTIVITY = "kz.tele2.tv/com.tangiblegames.mediaapp.MainActivity"
QINO_SEARCH = "content://kz.tele2.tv.ProviderVoiceSearch/search/search_suggest_query/"
LAMPA = "top.rootu.lampa"
LAMPA_ACTIVITY = "top.rootu.lampa/.MainActivity"
LAMPA_ONLINE = "modss_online"          # экран онлайн-источников плагина MODS's
# плееры, которые Lampa предлагает в «Выбор плеера»: если один из них впереди — фильм пошёл
PLAYERS = ("com.mxtech.videoplayer.pro", "com.mxtech.videoplayer.ad", "com.niklabs.pp", "org.videolan.vlc",
           "is.xyz.mpv", "com.brouken.player")
WIKIDATA = "https://www.wikidata.org/w/api.php"
WIKI_HEADERS = {"User-Agent": "home-media-assistant/1.0 (personal use)"}
MIN_SCORE = 0.8

ROW_RE = re.compile(r"^Row: \d+ (.*)$", re.M)
YEAR_RE = re.compile(r"\s*\(?\b((?:19|20)\d\d)\)?\s*$")
SERIES_RE = re.compile(r"\b(сериал|сезон|серия|серии)\b", re.I)


def norm(text: str) -> str:
    text = text.lower().replace("ё", "е")
    return " ".join(re.findall(r"\w+", text))


def split_year(query: str) -> tuple[str, int | None]:
    """«Брат 1997» → («Брат», 1997)."""
    m = YEAR_RE.search(query)
    if m and m.start() > 0:
        return query[:m.start()].strip(), int(m[1])
    return query.strip(), None


def score(query: str, title: str) -> float:
    import difflib

    a, b = norm(query), norm(title)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


# --- Qino -----------------------------------------------------------------------------------------

def qino_rows(out: str) -> list[dict]:
    """Вывод `content query` голосового поиска Qino → [{title, where, year, link}]."""
    rows = []
    for m in ROW_RE.finditer(out):
        line = m[1]
        link = re.search(r"suggest_intent_data=(qino://\S+?)(?:, suggest_|$)", line)
        title = re.search(r"suggest_text_1=(.*?), suggest_", line)
        if not link or not title:
            continue
        where = re.search(r"suggest_text_2=(.*?), suggest_", line)
        year = re.search(r"suggest_production_year=(\d{4})", line)
        rows.append({"title": title[1].strip(), "where": where[1].strip() if where else "",
                     "year": int(year[1]) if year else None, "link": link[1]})
    return rows


def qino_best(query: str, rows: list[dict], year: int | None = None) -> dict | None:
    """Самый похожий результат: точное название лучше похожего, год — если назван."""
    scored = [(score(query, r["title"]), i, r) for i, r in enumerate(rows)]
    return _pick([(s, i, r, r["year"]) for s, i, r in scored], year)


def _pick(items: list[tuple[float, int, dict, int | None]], year: int | None, prefer=lambda x: True) -> dict | None:
    """Из (похожесть, порядок, находка, год): точное название важнее похожего («Брат», а не «Брат 2»),
    дальше — год, если назван, и порядок выдачи. Год не тот — ничего, а не подмена."""
    good = [x for x in items if x[0] >= MIN_SCORE]
    exact = [x for x in good if x[0] >= 0.999]
    pool = exact or good
    if not pool:
        return None

    def key(x):
        same_year = year is not None and x[3] is not None and abs(x[3] - year) <= 1
        return (same_year, prefer(x[2]), x[0], -x[1])

    s, _, best, y = max(pool, key=key)
    if year and y and abs(y - year) > 1:
        return None
    return best


# Внутренний поиск Qino: экранная клавиатура. Точки — на экране 1920×1080; фокус там оранжевый (255, 80, 0)
QINO_ROWS = ("йцукенгшщзх", "фывапролджэ", "ячсмитьъбю")
QINO_SEARCH_ICON = (100, 85)
QINO_FIRST_RESULT = (74, 800)          # левая рамка первой карточки «Все»
QINO_SPACE_COL = 5                     # пробел — под буквами 4–6: вниз с 5-го столбца третьего ряда


def qino_focused(rgb) -> bool:
    r, g, b = rgb
    return r > 220 and 50 < g < 120 and b < 50


def qino_key_point(row: int, col: int) -> tuple[int, int]:
    return 88 + 80 * col, 212 + 68 * row        # угол клавиши, не буква


def qino_typed(title: str) -> str:
    """Что можно набрать на клавиатуре Qino: русские буквы и пробелы, прочее (цифры, знаки) пропускаем."""
    letters = set("".join(QINO_ROWS))
    out = "".join(ch if ch in letters or ch == " " else " " for ch in title.lower().replace("ё", "е"))
    return " ".join(out.split())


def qino_moves(text: str) -> tuple[list[str], int]:
    """Стрелки и OK от «й» до каждой буквы; пробел — вниз на широкую клавишу из 5-го столбца.
    Возвращает кнопки и ряд, где остался фокус (3 — ряд пробела)."""
    pos = {ch: (r, c) for r, row in enumerate(QINO_ROWS) for c, ch in enumerate(row)}
    r0, c0, keys = 0, 0, []
    for ch in text:
        if ch == " ":
            r, c = 2, QINO_SPACE_COL
        else:
            r, c = pos[ch]
        if r0 == 3:                     # с ряда пробела наверх — на 5-й столбец третьего ряда
            keys.append("up")
            r0, c0 = 2, QINO_SPACE_COL
        keys += ["down" if r > r0 else "up"] * abs(r - r0) + ["right" if c > c0 else "left"] * abs(c - c0)
        r0, c0 = r, c
        if ch == " ":
            keys.append("down")
            r0 = 3
        keys.append("ok")
    return keys, r0


def qino_search_cmd(query: str) -> str:
    from urllib.parse import quote

    return f"content query --uri {shlex.quote(QINO_SEARCH + quote(query))}"


def qino_open_cmd(link: str) -> tuple[str, ...]:
    return ("am", "start", "-a", "android.intent.action.VIEW", "-d", shlex.quote(link), "-n", QINO_ACTIVITY)


# --- Lampa ----------------------------------------------------------------------------------------

async def _wiki(client: httpx.AsyncClient, params: dict, timeout: float) -> dict:
    """Запрос к Wikidata; на «слишком часто» (429) — одна пауза и повтор."""
    import asyncio

    for attempt in (1, 2):
        r = await client.get(WIKIDATA, params=params, headers=WIKI_HEADERS, timeout=timeout)
        if r.status_code == 429 and attempt == 1:
            await asyncio.sleep(min(10.0, float(r.headers.get("retry-after") or 3)))
            continue
        r.raise_for_status()
        return r.json()
    return {}


ORDINALS = {"перв": 1, "втор": 2, "трет": 3, "четв": 4, "пят": 5, "шест": 6, "седьм": 7, "восьм": 8,
            "девят": 9, "десят": 10}
NUM = r"(\d{1,3}|(?:перв|втор|трет|четв[её]рт|пят|шест|седьм|восьм|девят|десят)\w*)"


def _num(word: str) -> int:
    if word.isdigit():
        return int(word)
    w = word.lower().replace("ё", "е")
    return next(v for k, v in ORDINALS.items() if w.startswith(k))


def split_episode(query: str) -> tuple[str, int | None, int | None]:
    """«Гангстерленд второй сезон 8 серия» → («Гангстерленд», 2, 8). Сезон и серия — в любом порядке."""
    season = episode = None
    for kind, pat in (("s", rf"(?:{NUM}\s+сезон\w*|сезон\w*\s+{NUM})"), ("e", rf"(?:{NUM}\s+сери\w*|сери\w*\s+{NUM})")):
        m = re.search(pat, query, re.I)
        if m:
            value = _num(m[1] or m[2])
            season, episode = (value, episode) if kind == "s" else (season, value)
            query = query[:m.start()] + " " + query[m.end():]
    return " ".join(query.replace(",", " ").split()), season, episode


def split_part(query: str) -> tuple[str, int | None]:
    """«Голодные игры 2», «Голодные игры часть 2», «вторая часть Голодных игр» → (название, 2)."""
    m = re.search(rf"\b{NUM}\s+част\w*|част\w*\s+{NUM}", query, re.I)
    if m:
        return " ".join((query[:m.start()] + " " + query[m.end():]).split()), _num(m[1] or m[2])
    m = re.search(r"\s(\d)\s*$", query)
    if m:
        return query[:m.start()].strip(" ,"), int(m[1])
    return query, None


async def tmdb_find(client: httpx.AsyncClient, query: str, year: int | None = None, series: bool | None = None,
                    timeout: float = 15.0, part: int | None = None) -> dict | None:
    """Фильм или сериал по названию → {tmdb, kind: movie|tv, title, original, year, imdb} из Wikidata."""
    # полнотекстовый поиск только среди элементов с номером TMDB: «Кости» не теряются среди одноимённых статей
    ids = []
    for props in (["P4983", "P4947"] if series else ["P4947", "P4983"]):
        data = await _wiki(client, {"action": "query", "list": "search", "format": "json", "srlimit": 10,
                                    "srsearch": f"{query} haswbstatement:{props}"}, timeout)
        ids += [x["title"] for x in (data.get("query") or {}).get("search", []) if x["title"] not in ids]
    if not ids:
        data = await _wiki(client, {"action": "wbsearchentities", "search": query, "language": "ru",
                                    "uselang": "ru", "format": "json", "limit": 12, "type": "item"}, timeout)
        ids = [x["id"] for x in (data.get("search") or [])]
    ids = ids[:40]
    if not ids:
        return None
    ents = {}
    for i in range(0, len(ids), 20):
        data = await _wiki(client, {"action": "wbgetentities", "ids": "|".join(ids[i:i + 20]), "format": "json",
                                    "props": "claims|labels|aliases", "languages": "ru|en"}, timeout)
        ents |= data.get("entities") or {}
    found = []
    for order, qid in enumerate(ids):
        e = ents.get(qid) or {}
        claims = e.get("claims") or {}

        def values(prop):
            return [(c.get("mainsnak") or {}).get("datavalue", {}).get("value") for c in claims.get(prop, [])]

        movie, tv = [v for v in values("P4947") if v], [v for v in values("P4983") if v]
        if not movie and not tv:
            continue
        labels = e.get("labels") or {}
        names = [labels.get(lang, {}).get("value", "") for lang in ("ru", "en")]
        names += [a.get("value", "") for lang in ("ru", "en") for a in (e.get("aliases") or {}).get(lang, [])]
        dates = sorted(v.get("time", "")[1:11] for v in values("P577") + values("P580")
                       if isinstance(v, dict) and re.match(r"^\+\d{4}", v.get("time", "")))
        years = [int(d[:4]) for d in dates]
        kind = "tv" if tv and (not movie or series) else "movie"
        imdb = next((v for v in values("P345") if isinstance(v, str)), "")
        found.append({"tmdb": int((tv if kind == "tv" else movie)[0]), "kind": kind,
                      "title": names[0] or names[1] or query, "original": names[1] or names[0] or query,
                      "year": years[0] if years else None, "imdb": imdb, "order": order,
                      "date": dates[0].replace("-00", "-01") if dates else "",
                      "score": max((score(query, n) for n in names if n), default=0.0)})
    if not found:
        return None

    if part:      # часть фильма: фильмы, чьё название начинается с названия первой части, по годам
        base = norm(query)
        films = sorted((x for x in found if x["kind"] == "movie" and x["year"]
                        and (x["score"] >= 0.999 or norm(x["title"]).startswith(base) or norm(x["original"]).startswith(base))),
                       key=lambda x: x["year"])
        return films[part - 1] if 0 < part <= len(films) else None
    return _pick([(x["score"], x["order"], x, x["year"]) for x in found], year,
                 prefer=lambda x: series is None or (x["kind"] == "tv") == series)


def lampa_activity(card: dict) -> str:
    """JSON для Lampa.Activity.push: сразу экран онлайн-источников MODS's для фильма или сериала."""
    date = card.get("date") or (f"{card['year']}-01-01" if card.get("year") else "")
    # плагин ищет по title и дате целиком: с одним годом или без title список выходит пустым
    movie = {"id": card["tmdb"], "source": "tmdb", "method": card["kind"], "imdb_id": card.get("imdb") or "",
             "title": card["title"], "original_title": card["original"]}
    if card["kind"] == "tv":
        movie |= {"name": card["title"], "original_name": card["original"], "first_air_date": date}
    else:
        movie |= {"release_date": date}
    return json.dumps({"url": "", "title": "Онлайн", "component": LAMPA_ONLINE, "search": card["title"],
                       "search_one": card["title"], "search_two": card["original"], "movie": movie, "page": 1},
                      ensure_ascii=False)


def lampa_open_cmd(card: dict) -> tuple[str, ...]:
    return ("am", "start", "-n", LAMPA_ACTIVITY, "--ez", "continueWatch", "true",
            "--es", "lampaActivity", shlex.quote(lampa_activity(card)))
