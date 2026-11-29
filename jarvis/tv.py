"""Телевизор на Android TV (Xiaomi TV и др.) через интеграцию Android TV Remote в Home Assistant.

В отличие от Google Cast (`media_player`), сущность `remote.*` реально усыпляет и будит экран телевизора
без заставки Home Assistant, нажимает кнопки пульта (стрелки, OK, Назад, Домой, громкость), открывает
приложения (YouTube, Кинопоиск, Rutube, VK Видео, Иви, Okko, Wink) и включает найденное видео YouTube.
"""
from __future__ import annotations

import asyncio
import re
from urllib.parse import quote_plus, urlsplit

import httpx

from . import pc

TIMEOUT = 8.0
SEARCH_TIMEOUT = 15.0

KEYS: dict[str, str] = {
    "up": "DPAD_UP",
    "down": "DPAD_DOWN",
    "left": "DPAD_LEFT",
    "right": "DPAD_RIGHT",
    "ok": "DPAD_CENTER",
    "back": "BACK",
    "home": "HOME",
    "menu": "MENU",
    "vol_up": "VOLUME_UP",
    "vol_down": "VOLUME_DOWN",
    "mute": "MUTE",
    "play_pause": "MEDIA_PLAY_PAUSE",
    "play": "MEDIA_PLAY",
    "pause": "MEDIA_PAUSE",
    "stop": "MEDIA_STOP",
    "next": "MEDIA_NEXT",
    "previous": "MEDIA_PREVIOUS",
    "ch_up": "CHANNEL_UP",
    "ch_down": "CHANNEL_DOWN",
    "input": "TV_INPUT",
}
REMOTE_COMMANDS = frozenset(KEYS.values()) | {"PLAY_PAUSE"}

# Приложения Android TV: человеческое имя / синонимы → activity (deep link или пакет Android)
APPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("YouTube", "https://www.youtube.com", ("youtube", "ютуб", "ютьюб", "ютубе")),
    ("Кинопоиск", "https://hd.kinopoisk.ru", ("кинопоиск", "kinopoisk", "hd.kinopoisk")),
    ("VK Видео", "https://vkvideo.ru", ("vk", "вк", "вк видео", "vk video", "vkvideo")),
    ("Rutube", "https://rutube.ru", ("rutube", "рутуб", "рутьюб")),
    ("Иви", "https://www.ivi.ru", ("иви", "ivi")),
    ("Okko", "https://okko.tv", ("окко", "okko")),
    ("Wink", "https://wink.ru", ("винк", "wink")),
    ("ТВ-вход", "com.xiaomi.mitv.tvplayer", ("тв", "каналы", "антенна", "эфир")),
)

ACTIVITY_NAMES: dict[str, str] = {
    "com.google.android.youtube.tv": "YouTube",
    "com.google.android.youtube.tvkids": "YouTube Kids",
    "ru.kinopoisk.tv": "Кинопоиск",
    "com.vk.vkvideo": "VK Видео",
    "ru.rutube.app": "Rutube",
    "ru.ivi.client": "Иви",
    "ru.more.play": "Okko",
    "ru.rt.video.app.tv": "Wink",
    "com.xiaomi.mitv.tvplayer": "ТВ",
    "com.mxtech.videoplayer.pro": "MX Player",
    "com.mxtech.videoplayer.ad": "MX Player",
    "org.videolan.vlc": "VLC",
    "com.plexapp.android": "Plex",
    "com.google.android.tvlauncher": "Главный экран",
    "com.mitv.tvhome": "Главный экран",
}

PACKAGE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z0-9_]+){1,8}$")

TOOL = {
    "name": "tv_control",
    "description": (
        "Управление телевизором (Android TV): настоящее включение и выключение без заставки, пульт, громкость, "
        "запуск приложений и видео YouTube на экране ТВ. "
        "action: power_on — включить ТВ; power_off — выключить ТВ в спящий режим; status — включён ли и что открыто; "
        "key — нажать кнопку пульта (key: up, down, left, right, ok, back, home, menu, vol_up, vol_down, mute, "
        "play_pause, play, pause, stop, next, previous, ch_up, ch_down, input; repeats — сколько раз, например 5 для громкости); "
        "app — открыть приложение или ссылку на ТВ (app: YouTube, Кинопоиск, VK Видео, Rutube, Иви, Okko, Wink, ТВ или https://…); "
        "youtube — найти видео на YouTube по query и сразу включить его на телевизоре."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["power_on", "power_off", "status", "key", "app", "youtube"]},
            "key": {"type": "string", "enum": list(KEYS)},
            "repeats": {"type": "integer", "minimum": 1, "maximum": 15},
            "app": {"type": "string"},
            "query": {"type": "string"},
        },
        "required": ["action"],
    },
}


class TVError(Exception):
    pass


def app_title(activity: str) -> str:
    """Читаемое название запущенного приложения Android TV по пакету или адресу."""
    raw = (activity or "").strip()
    if not raw:
        return ""
    if raw in ACTIVITY_NAMES:
        return ACTIVITY_NAMES[raw]
    low = raw.lower()
    for title, target, aliases in APPS:
        if low == target.lower() or any(a in low for a in aliases):
            return title
    return raw.rsplit(".", 1)[-1] if "." in raw and "://" not in raw else raw[:40]


def resolve_app(raw: str) -> tuple[str, str] | None:
    """(Название, activity) для известного приложения, https-ссылки или имени Android-пакета."""
    val = " ".join((raw or "").split())
    if not val or any(ord(c) < 32 for c in val):
        return None
    low = val.lower()
    for title, target, aliases in APPS:
        if low == title.lower() or low in aliases:
            return title, target
    if low.startswith(("http://", "https://")):
        parts = urlsplit(val)
        if parts.hostname and not re.search(r"\s", val):
            return parts.hostname, val
        return None
    if PACKAGE_RE.fullmatch(val):
        return app_title(val), val
    return None


async def search_youtube_url(query: str, ytdlp=pc.find_ytdlp, runner=pc._run) -> tuple[str, str]:
    """Найти видео YouTube: возвращает (url, подпись)."""
    q = " ".join((query or "").split())
    if not q:
        raise TVError("укажите, что найти на YouTube")
    binary = ytdlp()
    if binary:
        try:
            out = await runner(
                binary, "--flat-playlist", "--no-warnings", "--print",
                "%(id)s\t%(title)s\t%(channel)s", "ytsearch1:" + q, timeout=SEARCH_TIMEOUT,
            )
            m = re.match(r"([\w-]{11})\t([^\t\n]*)\t?([^\t\n]*)", out)
            if m:
                channel = m[3] if m[3] not in ("", "NA") else ""
                label = m[2] + (f" ({channel})" if channel else "")
                return f"https://www.youtube.com/watch?v={m[1]}", label
        except pc.PCError:
            pass
    return f"https://www.youtube.com/results?search_query={quote_plus(q)}", f"поиск «{q}»"


class TV:
    def __init__(self, url: str, token: str, entity_id: str = "", client: httpx.AsyncClient | None = None):
        self.url, self.token, self.preferred = url.rstrip("/"), token, entity_id.strip()
        self.enabled = bool(url and token)
        self._client = client or httpx.AsyncClient(timeout=TIMEOUT)

    async def _rest(self, method: str, path: str, **kw):
        if not self.enabled:
            raise TVError("Home Assistant не подключён")
        try:
            r = await self._client.request(
                method, self.url + path, headers={"Authorization": f"Bearer {self.token}"}, **kw,
            )
        except httpx.HTTPError as e:
            raise TVError(f"Home Assistant недоступен: {e}") from e
        if r.status_code >= 400:
            raise TVError(f"Home Assistant ответил {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else None

    async def find_entity(self) -> dict:
        """Найти сущность remote.* телевизора Android TV (исключая пустые ИК-заглушки supported_features=0)."""
        if self.preferred:
            st = await self._rest("GET", f"/api/states/{self.preferred}")
            if not st:
                raise TVError(f"сущность телевизора {self.preferred} не найдена")
            return st
        states = await self._rest("GET", "/api/states") or []
        remotes = [
            s for s in states
            if str(s.get("entity_id", "")).startswith("remote.")
            and int((s.get("attributes") or {}).get("supported_features") or 0) > 0
        ]
        if not remotes:
            raise TVError(
                "Телевизор Android TV ещё не сопряжён в Home Assistant (нужна интеграция Android TV Remote)."
            )
        # Предпочитаем тот, у которого в имени есть tv / телевизор или атрибут current_activity
        remotes.sort(key=lambda s: (
            "current_activity" not in (s.get("attributes") or {}),
            not bool(re.search(r"tv|тв|телевиз|mi", (s.get("attributes") or {}).get("friendly_name", "") + s["entity_id"], re.I)),
        ))
        return remotes[0]

    async def call(self, args: dict) -> str:
        action = str(args.get("action") or "").strip()
        st = await self.find_entity()
        eid = st["entity_id"]
        attrs = st.get("attributes") or {}
        name = attrs.get("friendly_name") or "Телевизор"
        if st.get("state") == "unavailable":
            raise TVError(f"{name} сейчас не в сети")

        if action == "status":
            on = st.get("state") == "on"
            act = app_title(str(attrs.get("current_activity") or ""))
            return f"{name}: {'включён' if on else 'выключен'}" + (f", открыто: {act}." if on and act else ".")

        if action == "power_on":
            await self._rest("POST", "/api/services/remote/turn_on", json={"entity_id": eid})
            return "Включил телевизор."

        if action == "power_off":
            await self._rest("POST", "/api/services/remote/turn_off", json={"entity_id": eid})
            return "Выключил телевизор."

        if action == "key":
            k = str(args.get("key") or "").strip()
            cmd = KEYS.get(k)
            if not cmd:
                raise TVError(f"неизвестная кнопка: {k}")
            repeats = max(1, min(15, int(args.get("repeats") or 1)))
            payload: dict = {"entity_id": eid, "command": cmd}
            if repeats > 1:
                payload["num_repeats"] = repeats
                payload["delay_secs"] = 0.15
            await self._rest("POST", "/api/services/remote/send_command", json=payload)
            return "Готово."

        if action == "app":
            raw = str(args.get("app") or "").strip()
            resolved = resolve_app(raw)
            if not resolved:
                raise TVError(f"не знаю приложение «{raw}»; назовите YouTube, Кинопоиск, VK Видео, Rutube, Иви, Okko, Wink или ссылку https://")
            title, activity = resolved
            await self._rest("POST", "/api/services/remote/turn_on", json={"entity_id": eid, "activity": activity})
            return f"Открыл {title} на телевизоре."

        if action == "youtube":
            url, label = await search_youtube_url(str(args.get("query") or ""))
            await self._rest("POST", "/api/services/remote/turn_on", json={"entity_id": eid, "activity": url})
            return f"Включил на телевизоре: {label}."

        raise TVError(f"неизвестное действие: {action}")
