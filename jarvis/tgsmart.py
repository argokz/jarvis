"""Умные кнопки Telegram: контекстные пульты под ответом и меню быстрых действий.

После ответа ассистента бот смотрит, о чём был разговор (какие инструменты вызывались и что написано),
и прикрепляет подходящий пульт: музыка (⏮ ⏯ ⏭, громкость), телевизор (стрелки, OK, громкость, приложения),
дом (переключатели света и розеток), громкость ПК, таймеры, вкладки. Нажатия выполняются напрямую — без
модели: мгновенно и бесплатно. Клавиатуры описаны данными (текст, callback) — их легко проверять тестами.
"""
from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable

Button = tuple[str, str]          # (подпись, callback_data ≤ 64 байт)
Keyboard = list[list[Button]]

MENU_MUSIC, MENU_TV, MENU_HOME, MENU_PC, MENU_PLANS, MENU_TABS = (
    "🎵 Музыка", "📺 Телевизор", "🏠 Дом", "💻 Компьютер", "⏰ Планы", "📑 Вкладки",
)
MENU_ITEMS = (MENU_MUSIC, MENU_TV, MENU_HOME, MENU_PC, MENU_PLANS, MENU_TABS)

_MUSIC_RE = re.compile(r"музык|волн|трек|песн|плейлист|альбом|исполнител|послушат|радио|спотиф|яндекс.?музык", re.I)
_TV_RE = re.compile(r"телевиз|\bтв\b|телик|кинопоиск|ютуб на|окко|иви\b|wink|rutube|рутуб", re.I)
_HOME_RE = re.compile(r"свет|ламп|люстр|розетк|кондиционер|обогрев|увлажнит|штор|выключател", re.I)
_PLAN_RE = re.compile(r"таймер|будильник|напомина|запланир", re.I)
_TABS_RE = re.compile(r"вкладк", re.I)

HOME_DOMAINS = ("light", "switch", "fan", "climate", "humidifier", "cover")


def detect(user_text: str, reply_text: str = "", tools: Iterable[str] = ()) -> list[str]:
    """Какие пульты уместны после этого хода: music, tv, home, volume, plans, tabs (по порядку важности)."""
    names = {t.removeprefix("mcp__jarvis__").removeprefix("mcp__home__") for t in tools}
    said = f"{user_text}\n{reply_text}"
    out: list[str] = []

    def add(kind: str) -> None:
        if kind not in out:
            out.append(kind)

    if names & {"music_play", "pc_media"} or _MUSIC_RE.search(user_text):
        add("music")
    if "tv_control" in names or _TV_RE.search(user_text):
        add("tv")
    if any(n.startswith("Hass") for n in names) or _HOME_RE.search(user_text):
        add("home")
    if "pc_volume" in names and "music" not in out:
        add("volume")
    if names & {"schedule_set", "schedule_list", "schedule_cancel"} or _PLAN_RE.search(said):
        add("plans")
    if "pc_browser_tabs" in names or _TABS_RE.search(user_text):
        add("tabs")
    return out[:2]  # не больше двух пультов под одним ответом


# --- клавиатуры ---------------------------------------------------------------------------------

def music_kb() -> Keyboard:
    return [
        [("⏮", "x:m:previous"), ("⏸ Пауза", "x:m:pause"), ("▶️ Дальше", "x:m:play"), ("⏭", "x:m:next")],
        [("🔉 Тише", "x:m:vol_down"), ("🔊 Громче", "x:m:vol_up"), ("⏹ Стоп", "x:m:stop")],
        [("🌊 Моя волна", "x:m:wave"), ("ℹ️ Что играет", "x:m:status")],
    ]


def tv_kb() -> Keyboard:
    return [
        [("⏻ Вкл", "x:t:power_on"), ("⏯", "x:t:play_pause"), ("🔇", "x:t:mute"), ("💤 Выкл", "x:t:power_off")],
        [("🔉", "x:t:vol_down"), ("⬆️", "x:t:up"), ("🔊", "x:t:vol_up")],
        [("⬅️", "x:t:left"), ("OK", "x:t:ok"), ("➡️", "x:t:right")],
        [("↩️ Назад", "x:t:back"), ("⬇️", "x:t:down"), ("🏠 Домой", "x:t:home")],
        [("▶ YouTube", "x:ta:YouTube"), ("🎬 Кинопоиск", "x:ta:Кинопоиск"), ("ℹ️ Статус", "x:t:status")],
    ]


def volume_kb() -> Keyboard:
    return [[("🔉 −10", "x:v:down"), ("🔇", "x:v:mute"), ("🔊 +10", "x:v:up"), ("ℹ️", "x:v:get")]]


def pc_kb() -> Keyboard:
    return [
        *volume_kb(),
        [("⏯ Плеер", "x:m:toggle"), ("⏭ След.", "x:m:next"), ("📑 Вкладки", "x:open:tabs")],
        [("🖥 Что запущено", "x:pc:apps"), ("🔒 Заблокировать", "x:pc:lock")],
    ]


def plans_kb() -> Keyboard:
    return [[("📋 Что запланировано", "x:s:list"), ("⏱ Таймер 5 мин", "x:s:t5"), ("⏱ 15 мин", "x:s:t15")]]


def home_kb(items: list[dict], limit: int = 12) -> Keyboard:
    """Переключатели устройств; callback по номеру в кэше (entity_id бывают длиннее 64 байт)."""
    rows: Keyboard = []
    row: list[Button] = []
    for i, it in enumerate(items[:limit]):
        mark = "🟢" if it.get("on") else "⚪️"
        row.append((f"{mark} {str(it.get('name') or it.get('entity_id'))[:22]}", f"x:h:{i}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("🔄 Обновить", "x:open:home"), ("↩️ Отменить последнее", "x:hu:undo")])
    return rows


def tabs_kb(tabs: list[dict], limit: int = 8) -> Keyboard:
    rows: Keyboard = [[(f"✕ {str(t.get('title') or t.get('url'))[:30]}", f"x:bc:{i}")] for i, t in enumerate(tabs[:limit])]
    rows.append([("🔄 Обновить", "x:open:tabs")])
    return rows


def home_items(overview: dict) -> list[dict]:
    """Управляемые переключатели из сводки Panel.overview(): свет, розетки, климат."""
    out = []
    for it in overview.get("items") or []:
        eid = str(it.get("entity_id") or "")
        if eid.split(".", 1)[0] in HOME_DOMAINS and it.get("control") and it.get("available", True):
            out.append(it)
    out.sort(key=lambda it: (not it.get("on"), str(it.get("area") or ""), str(it.get("name") or "")))
    return out


# --- исполнение нажатий -------------------------------------------------------------------------

class Remote:
    """Выполняет действия кнопок без модели: музыка ПК/Станции, ТВ, громкость, дом, расписание, вкладки."""

    def __init__(self, tunes=None, computer=None, tv=None, panel=None, scheduler=None, workstation=None):
        self.tunes, self.computer, self.tv, self.panel = tunes, computer, tv, panel
        self.scheduler, self.ws = scheduler, workstation
        self.home_cache: list[dict] = []
        self.tabs_cache: list[dict] = []

    @property
    def player(self):
        return self.tunes.player if self.tunes is not None and getattr(self.tunes, "sources", None) else None

    @property
    def station(self):
        return getattr(self.tunes, "station", None) if self.tunes is not None else None

    async def music(self, action: str) -> str:
        if action == "wave":
            if self.tunes is None or not self.tunes.available:
                return "Музыка не подключена."
            return await self.tunes.play({"query": "моя волна"}, "telegram")
        p = self.player
        if p is not None and p.active:
            if action in ("vol_up", "vol_down"):
                return await self._pc_volume("up" if action == "vol_up" else "down")
            if action == "status":
                return p.status()
            return p.control(action)
        st = self.station
        if st is not None:
            with contextlib.suppress(Exception):
                info = await st.state()
                if info.get("state") in ("playing", "paused", "buffering"):
                    if action == "status":
                        a = info.get("attributes") or {}
                        track = " — ".join(x for x in (a.get("media_artist"), a.get("media_title")) if x)
                        return f"Станция ({'играет' if info['state'] == 'playing' else 'на паузе'}): {track or 'без названия'}"
                    return await st.control(action)
        if self.computer is not None:
            if action in ("vol_up", "vol_down"):
                return await self._pc_volume("up" if action == "vol_up" else "down")
            return await self.computer.media(action)
        return "Сейчас ничего не играет."

    async def _pc_volume(self, action: str) -> str:
        if self.computer is None:
            return "Управление компьютером выключено."
        return await self.computer.volume(action, 10 if action in ("up", "down") else None, "media")

    async def volume(self, action: str) -> str:
        return await self._pc_volume(action)

    async def tv_key(self, key: str) -> str:
        if self.tv is None:
            return "Телевизор не подключён."
        if key in ("power_on", "power_off", "status"):
            return await self.tv.call({"action": key})
        return await self.tv.call({"action": "key", "key": key})

    async def tv_app(self, app: str) -> str:
        if self.tv is None:
            return "Телевизор не подключён."
        return await self.tv.call({"action": "app", "app": app})

    async def load_home(self) -> list[dict]:
        if self.panel is None or not getattr(self.panel, "enabled", False):
            self.home_cache = []
            return []
        self.home_cache = home_items(await self.panel.overview())
        return self.home_cache

    async def home_toggle(self, index: int) -> str:
        if not 0 <= index < len(self.home_cache):
            return "Список устарел — нажмите «Обновить»."
        it = self.home_cache[index]
        domain = str(it["entity_id"]).split(".", 1)[0]
        action = ("off" if it.get("on") else "on") if domain in ("climate", "cover") else "toggle"
        await self.panel.act(it["entity_id"], action)
        it["on"] = not it.get("on")
        return f"{it.get('name') or it['entity_id']}: {'включено' if it['on'] else 'выключено'}"

    async def home_undo(self) -> str:
        if self.panel is None:
            return "Дом не подключён."
        res = await self.panel.undo()
        return f"Вернул: {res.get('name') or res.get('entity_id', '')}"

    async def plans(self, action: str) -> str:
        if self.scheduler is None:
            return "Планировщик не подключён."
        if action == "list":
            return await self.scheduler.call("schedule_list", {}, "telegram")
        minutes = {"t5": 5, "t15": 15}.get(action)
        if minutes:
            return await self.scheduler.call("schedule_set", {"kind": "timer", "in_seconds": minutes * 60}, "telegram")
        return "Неизвестное действие."

    async def load_tabs(self) -> list[dict]:
        if self.ws is None:
            self.tabs_cache = []
            return []
        self.tabs_cache = (await self.ws.list_tabs()).get("tabs") or []
        return self.tabs_cache

    async def close_tab(self, index: int) -> str:
        if self.ws is None or not 0 <= index < len(self.tabs_cache):
            return "Список вкладок устарел — нажмите «Обновить»."
        t = self.tabs_cache.pop(index)
        await self.ws.close_tabs(tab_id=str(t["id"]))
        return f"Закрыл: {t.get('title') or t.get('url')}"

    async def pc(self, action: str) -> str:
        if action == "apps":
            if self.ws is None:
                return "Управление компьютером выключено."
            return await self.ws.call("pc_apps", {"action": "running"})
        if action == "lock" and self.computer is not None:
            return await self.computer.power("lock")
        return "Недоступно."
