"""Настройки из приложения поверх .env: владелец меняет их на экране «Настройки», а не правкой файла.

Значения лежат в data/settings.json (права 600) и при запуске ядра перекрывают .env. Ключи (токены, API-ключи)
можно задать и заменить, но не прочитать: наружу уходит только «задан» или «не задан».
Ядро читает настройки один раз при запуске, поэтому после сохранения его нужно перезапустить — кнопкой
на том же экране. Исключение — LIVE: их ядро применяет сразу (api.settings_put).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import wake


@dataclass(frozen=True)
class Field:
    key: str
    title: str
    group: str
    kind: str = "text"          # text, number, bool, select, secret, list
    hint: str = ""
    default: str = ""
    options: tuple[str, ...] = ()   # для select — допустимые значения; для text — подсказки (можно своё)
    low: float = 0
    high: float = 0
    pattern: str = ""           # для text: каким должно быть значение


MODELS = ("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5", "claude-fable-5-1")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MODES = ("normal", "focus", "guests", "night")

FIELDS: tuple[Field, ...] = (
    # Ассистент
    Field("JARVIS_WAKE_WORDS", "Имя и слова активации", "Ассистент",
          hint="Через запятую, как слышится по-русски; первое — имя ассистента: «клод, клут». Действует сразу",
          default="джарвис"),
    Field("JARVIS_TTS_VOICE", "Голос", "Ассистент", options=("xenia", "baya", "kseniya", "aidar", "eugene"),
          hint="Голос сервера синтеза: у Silero — xenia, baya, kseniya, aidar, eugene. Действует сразу"),
    Field("JARVIS_QUIET_HOURS", "Тихие часы (без голоса ночью)", "Ассистент",
          options=("23:00-08:00", "22:30-07:30", "00:00-08:00"),
          pattern=r"(([01]?\d|2[0-3]):[0-5]\d-([01]?\d|2[0-3]):[0-5]\d)?",
          hint="ЧЧ:ММ-ЧЧ:ММ (например, 23:00-08:00): фоновые реплики и напоминания идут тихо текстом, будильники звенят. Действует сразу"),
    Field("JARVIS_MODE", "Режим работы", "Ассистент", "select", options=MODES, default="normal",
          hint="normal — обычный; focus — работаю (без голоса в фоне и без push); guests — гости (без личного вслух); night — ночь. Действует сразу"),
    Field("JARVIS_AGENT_SOFT_USD", "Мягкий потолок агента в день, $", "Ассистент", "number", default="0", low=0, high=500,
          hint="После этой суммы за день чат отвечает быстрой моделью вместо полной (0 — выкл.). Действует сразу"),
    Field("JARVIS_DAILY_DIGEST_AT", "Вечерняя выжимка в журнал (ЧЧ:ММ)", "Ассистент",
          options=("22:30", "23:00", "23:30"),
          pattern=r"(([01]?\d|2[0-3]):[0-5]\d)?",
          hint="Каждый вечер записывает сводку дня в 40_Journal/ГГГГ-ММ-ДД.md (пусто — только вручную). Действует сразу"),
    Field("JARVIS_LOCAL_LLM_URL", "Локальная модель (офлайн-фолбэк, URL)", "Ассистент",
          hint="Например http://127.0.0.1:11434/v1 (Ollama / llama.cpp) — подхватывает команды дома и ПК без интернета. Действует сразу"),
    Field("JARVIS_LOCAL_LLM_MODEL", "Имя локальной модели", "Ассистент", default="qwen2.5:7b",
          hint="Модель в Ollama или llama.cpp с поддержкой инструментов (qwen2.5:7b, llama3.2). Действует сразу"),
    Field("JARVIS_IMAP_HOST", "Почта IMAP (сервер, только чтение)", "Возможности",
          hint="Например imap.gmail.com или imap.yandex.ru (SSL, порт 993)"),
    Field("JARVIS_IMAP_USER", "Почта IMAP (логин)", "Возможности"),
    Field("JARVIS_IMAP_PASSWORD", "Почта IMAP (пароль приложения)", "Возможности", "secret"),
    Field("JARVIS_MODEL", "Модель агента", "Ассистент", options=MODELS, default="claude-sonnet-5-5",
          pattern=r"[a-z0-9][a-z0-9.\-]{2,60}"),
    Field("JARVIS_EFFORT", "Усердие агента", "Ассистент", "select", options=EFFORTS, default="medium",
          hint="Выше — точнее и дороже"),
    Field("JARVIS_ROUTER_MODEL", "Быстрая модель", "Ассистент", options=MODELS, default="claude-haiku-5-5",
          pattern=r"[a-z0-9][a-z0-9.\-]{2,60}", hint="Отвечает голосу и в быстром режиме чата"),
    Field("JARVIS_MAX_BUDGET_USD", "Потолок на ход агента, $", "Ассистент", "number", default="1.0", low=0.05, high=20),
    Field("JARVIS_DAILY_BUDGET_USD", "Потолок расходов в день, $", "Ассистент", "number", default="10", low=0, high=500,
          hint="Агент и быстрая модель вместе; 0 — без потолка"),
    Field("JARVIS_SESSION_IDLE_MIN", "Новый разговор после паузы, мин", "Ассистент", "number", default="30",
          low=0, high=1440, hint="0 — не начинать; длинная сессия дороже"),
    Field("JARVIS_VOICE_AGENT_TIMEOUT", "Сколько голос ждёт агента, с", "Ассистент", "number", default="25",
          low=5, high=120, hint="Дольше — ответ придёт в Telegram"),
    Field("JARVIS_AGENT_TURN_TIMEOUT", "Предел одного хода агента, с", "Ассистент", "number", default="600",
          low=60, high=3600, hint="Зависшая задача останавливается и не держит очередь"),
    # Возможности
    Field("JARVIS_PC_CONTROL", "Управление компьютером и музыка на ПК", "Возможности", "bool"),
    Field("JARVIS_SCREEN", "Снимок экрана по просьбе", "Возможности", "bool"),
    Field("JARVIS_BROWSER", "Интернет через браузер", "Возможности", "bool"),
    Field("JARVIS_BROWSER_HEADLESS", "Браузер без окна", "Возможности", "bool",
          hint="Поисковики тогда чаще просят проверку"),
    Field("JARVIS_BROWSER_BUDGET_USD", "Потолок на поручение в браузере, $", "Возможности", "number",
          default="0.3", low=0.05, high=5),
    Field("JARVIS_OPEN_ROOTS", "Папки для поиска файлов", "Возможности", "list",
          hint="По одной на строку; пусто — поиск файлов выключен"),
    Field("JARVIS_PRINTER", "Принтер", "Возможности", hint="Пусто — системный по умолчанию"),
    Field("JARVIS_MUSIC_SOURCE", "Музыка по умолчанию", "Возможности", "select", options=("", "youtube", "yandex"),
          hint="Пусто — Яндекс, если задан токен, иначе YouTube"),
    Field("JARVIS_STATION_ENTITY", "Плеер Яндекс Станции", "Возможности",
          pattern=r"(media_player\.[a-z0-9_]+)?", hint="Пусто — первая Станция в Home Assistant"),
    Field("JARVIS_TV_ENTITY", "Пульт телевизора Android TV", "Возможности",
          pattern=r"(remote\.[a-z0-9_]+)?", hint="Пусто — первый пульт Android TV в Home Assistant"),
    Field("JARVIS_TV_ADB", "Адрес телевизора для ADB", "Возможности",
          pattern=r"([a-z0-9.-]+(:\d{1,5})?)?",
          hint="IP телевизора, например 192.168.0.184; на ТВ включите отладку по сети. Открывает приложения "
               "по пакету и каналы по номеру"),
    Field("JARVIS_TV_PLAYLIST", "Плейлист каналов Perfect Player (ссылка M3U)", "Возможности", "secret",
          hint="Та же ссылка, что в Perfect Player: по ней «включи Первый канал» находит номер канала"),
    Field("JARVIS_WEATHER_PLACE", "Город для погоды", "Возможности",
          hint="Название («Алматы») или «широта, долгота»; пусто — погоды нет. Данные — Open-Meteo, без ключа"),
    # Умный дом
    Field("HASS_URL", "Адрес Home Assistant", "Умный дом", pattern=r"(https?://[^\s]+)?", default=""),
    Field("HASS_TOKEN", "Токен Home Assistant", "Умный дом", "secret",
          hint="Профиль HA → Безопасность → Долгосрочный токен"),
    Field("HASS_MCP_PATH", "Что видит ассистент", "Умный дом", "select", options=("/api/mcp/assist", "/api/mcp"),
          default="/api/mcp/assist", hint="/api/mcp/assist — только открытое ассистенту; /api/mcp — всё"),
    Field("JARVIS_HOME_LIVE", "Живые состояния на вкладке «Дом»", "Умный дом", "bool", default="1"),
    Field("JARVIS_CONFIRM_ENTITIES", "Устройства с подтверждением", "Умный дом", "list",
          hint="По одному на строку: entity_id (switch.boiler) или слово из названия («ворота», «бойлер»). Действует сразу"),
    Field("JARVIS_DOOR_ALERT_MIN", "Напоминать об открытой двери/окне через, мин", "Умный дом", "number",
          default="15", low=0, high=720, hint="0 — не напоминать; датчики протечки и дыма срабатывают мгновенно всегда. Действует сразу"),
    Field("JARVIS_CALL_PAUSE", "Пауза ТВ, Станции и плееров во время звонка на ПК", "Умный дом", "bool",
          hint="Микрофон занят программой звонков или включена камера — всё играющее на паузу, после звонка — обратно. Действует сразу"),
    Field("JARVIS_CALL_APPS", "Программы звонков (через запятую)", "Умный дом",
          hint="Пусто — Telegram, Zoom, Discord, Teams, Slack, браузеры (Meet) и т. п. Действует сразу"),
    Field("JARVIS_HASS_PC_SENSORS", "Датчики ПК в Home Assistant", "Умный дом", "bool",
          hint="binary_sensor.jarvis_pc_in_call, …_mic_busy, …_camera_busy, sensor.jarvis_pc_cpu, sensor.jarvis_pc_ram. Действует сразу"),
    Field("JARVIS_WEBHOOK_TOKEN", "Токен вебхука Home Assistant", "Умный дом", "secret",
          hint="Заголовок X-Jarvis-Token для POST /home/webhook (датчики протечки, дыма, двери). Действует сразу"),
    Field("JARVIS_EXTRA_MCP", "Свои серверы MCP", "Возможности", "list",
          hint="По одному на строку: имя=https://адрес/mcp (или имя=https://адрес/mcp|confirm — каждый вызов с подтверждением). Действует сразу"),
    # Связь
    Field("TELEGRAM_BOT_TOKEN", "Токен Telegram-бота", "Связь", "secret", hint="От @BotFather"),
    Field("TELEGRAM_ALLOWED_IDS", "Кому бот отвечает", "Связь", pattern=r"[0-9, ]*",
          hint="Числовые id Telegram через запятую"),
    Field("NTFY_URL", "Сервер push-уведомлений", "Связь", options=("https://ntfy.sh",), pattern=r"(https?://[^\s]+)?"),
    Field("NTFY_TOPIC", "Тема push-уведомлений", "Связь", pattern=r"[A-Za-z0-9_\-]{0,64}",
          hint="Длинное случайное имя: тема на ntfy.sh открыта всем, кто его знает"),
    Field("NTFY_TOKEN", "Токен ntfy", "Связь", "secret", hint="Только для закрытой темы на своём сервере"),
    # Надёжность
    Field("JARVIS_WATCH_MIN", "Сторож: проверка раз в, мин", "Надёжность", "number", default="5", low=0, high=1440,
          hint="0 — выключить"),
    Field("JARVIS_BACKUP_DIR", "Папка резервных копий", "Надёжность", hint="Лучше на другом диске; пусто — не делать"),
    Field("JARVIS_BACKUP_KEEP", "Сколько копий хранить", "Надёжность", "number", default="14", low=1, high=365),
    Field("JARVIS_BACKUP_HOURS", "Копия раз в, ч", "Надёжность", "number", default="24", low=1, high=720),
    # Claude Code в проектах: правки кода в отдельной копии, коммит и push — после «да» владельца
    Field("JARVIS_CODE_ENABLED", "Запуски Claude Code в проектах", "Claude Code", "bool",
          hint="Работают, только когда проба песочницы прошла"),
    Field("JARVIS_CODE_ROOTS", "Папки с проектами", "Claude Code", "list", default="~/projects",
          hint="По одной на строку; проекты — только из них"),
    Field("JARVIS_CODE_MODEL", "Модель Claude Code", "Claude Code", options=MODELS,
          pattern=r"([a-z0-9][a-z0-9.\-]{2,60})?", hint="Пусто — модель агента"),
    Field("JARVIS_CODE_BUDGET_USD", "Потолок на запуск по умолчанию, $", "Claude Code", "number", default="2",
          low=0.2, high=5),
    Field("JARVIS_CODE_DAILY_USD", "Потолок запусков на день, $", "Claude Code", "number", default="10",
          low=0.5, high=100),
    Field("JARVIS_CODE_MAX_TURNS", "Шагов на запуск", "Claude Code", "number", default="60", low=5, high=200),
    Field("JARVIS_CODE_WALL_MIN", "Время на запуск, мин", "Claude Code", "number", default="45", low=5, high=180),
    # Ключи сервисов
    Field("ANTHROPIC_API_KEY", "Ключ Anthropic API", "Ключи", "secret"),
    Field("YANDEX_MUSIC_TOKEN", "Токен Яндекс Музыки", "Ключи", "secret", hint="Нужна подписка Плюс"),
    Field("NOTION_TOKEN", "Токен Notion", "Ключи", "secret"),
    Field("NOTION_PARENT_PAGE", "Страница Notion для новых", "Ключи", hint="Ссылка или id"),
    Field("GITHUB_TOKEN", "Токен GitHub", "Ключи", "secret", hint="Только чтение"),
)
BY_KEY = {f.key: f for f in FIELDS}
# Применяются в работающем ядре сразу после сохранения — перезапуск не нужен
LIVE = frozenset({
    "JARVIS_WAKE_WORDS", "JARVIS_TTS_VOICE", "JARVIS_QUIET_HOURS",
    "JARVIS_CONFIRM_ENTITIES", "JARVIS_WEBHOOK_TOKEN",
    "JARVIS_MODE", "JARVIS_AGENT_SOFT_USD",
    "JARVIS_DOOR_ALERT_MIN", "JARVIS_EXTRA_MCP", "JARVIS_DAILY_DIGEST_AT",
    "JARVIS_CALL_PAUSE", "JARVIS_HASS_PC_SENSORS", "JARVIS_CALL_APPS",
    "JARVIS_LOCAL_LLM_URL", "JARVIS_LOCAL_LLM_MODEL", "JARVIS_TV_ADB", "JARVIS_TV_PLAYLIST",
})


class SettingsError(Exception):
    pass


def path() -> Path:
    return Path(os.getenv("JARVIS_SETTINGS", "./data/settings.json")).expanduser()


def read(p: Path | None = None) -> dict[str, str]:
    """Сохранённые из приложения значения. Битый файл или чужие ключи не ломают запуск — просто пропускаются."""
    try:
        data = json.loads((p or path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in BY_KEY and isinstance(v, str)} if isinstance(data, dict) else {}


@dataclass
class Applied:
    """Что было в окружении до наложения и что наложено: по ним видно источник значения и нужен ли перезапуск."""
    base: dict[str, str | None] = field(default_factory=dict)
    overrides: dict[str, str] = field(default_factory=dict)


APPLIED = Applied()


def apply(environ=os.environ, p: Path | None = None) -> Applied:
    """Наложить сохранённые значения на окружение. Вызывается один раз — до того, как ядро прочтёт настройки."""
    overrides = read(p)
    APPLIED.base = {f.key: environ.get(f.key) for f in FIELDS}
    APPLIED.overrides = dict(overrides)
    for key, value in overrides.items():
        environ[key] = value
    return APPLIED


def clean(f: Field, value: str) -> str:
    """Проверить значение поля и привести его к виду, в котором его ждёт config.py."""
    if not isinstance(value, str):
        raise SettingsError(f"{f.title}: нужна строка")
    text = value.strip() if f.kind != "list" else value
    if any(ord(c) < 32 and c != "\n" for c in text) or len(text) > 4000:
        raise SettingsError(f"{f.title}: недопустимые знаки или слишком длинно")
    if f.kind == "bool":
        if text.lower() not in ("", "0", "1", "true", "false"):
            raise SettingsError(f"{f.title}: да или нет")
        return "1" if text.lower() in ("1", "true") else ""
    if f.kind == "number":
        try:
            n = float(text.replace(",", "."))
        except ValueError:
            raise SettingsError(f"{f.title}: нужно число") from None
        if not f.low <= n <= f.high:
            raise SettingsError(f"{f.title}: от {f.low:g} до {f.high:g}")
        return f"{n:g}"
    if f.kind == "select" and text not in f.options:
        raise SettingsError(f"{f.title}: одно из {', '.join(o or '«пусто»' for o in f.options)}")
    if f.kind == "list":  # строки → «;», как ждёт config._paths
        parts = [p.strip() for p in re.split(r"[\n;]", text) if p.strip()]
        return ";".join(parts)
    if "\n" in text:
        raise SettingsError(f"{f.title}: одной строкой")
    if f.key == "JARVIS_WAKE_WORDS":
        return _wake_words(f, text)
    if f.pattern and not re.fullmatch(f.pattern, text):
        raise SettingsError(f"{f.title}: неверный вид значения")
    return text


def _wake_words(f: Field, text: str) -> str:
    """Имена через запятую: без знаков вокруг, без повторов, не короче трёх букв.

    Пустой список оставил бы голос глухим, а имя из одной-двух букв («а», «ну») звучит в каждой фразе.
    """
    out: list[str] = []
    seen: set[str] = set()
    for part in wake.parse(text):
        phrase = " ".join(re.findall(r"\w+", part))
        key = " ".join(wake.words(phrase))  # регистр и «ё» не важны
        if key in seen:
            continue
        if sum(len(w) for w in key.split()) < 3 or all(w in wake.FILLER for w in key.split()):
            raise SettingsError(f"{f.title}: «{phrase}» — слишком коротко, будет срабатывать на обычные слова")
        if len(phrase) > 40 or len(key.split()) > 4:
            raise SettingsError(f"{f.title}: «{phrase[:40]}» — слишком длинно, нужно имя или короткая фраза")
        seen.add(key)
        out.append(phrase)
    if not out:
        raise SettingsError(f"{f.title}: нужно хотя бы одно имя")
    if len(out) > 10:
        raise SettingsError(f"{f.title}: не больше десяти")
    return ", ".join(out)


def take_live(key: str, environ=os.environ, saved: dict[str, str] | None = None) -> str:
    """Применить поле из LIVE в работающем ядре: окружение и APPLIED — как после запуска с этим файлом.

    Возвращает действующее значение: из приложения, иначе из .env, иначе по умолчанию.
    """
    saved = read() if saved is None else saved
    if key in saved:
        environ[key] = APPLIED.overrides[key] = saved[key]
    else:
        APPLIED.overrides.pop(key, None)
        if APPLIED.base.get(key) is None:
            environ.pop(key, None)
        else:
            environ[key] = APPLIED.base[key]
    return environ.get(key) or BY_KEY[key].default


def describe(saved: dict[str, str] | None = None) -> dict:
    """Поля для экрана: значение, откуда оно и нужен ли перезапуск. Значений ключей здесь нет."""
    saved = read() if saved is None else saved
    out = []
    for f in FIELDS:
        if f.key in saved:
            value, source = saved[f.key], "app"
        elif APPLIED.base.get(f.key):
            value, source = APPLIED.base[f.key] or "", "env"
        else:
            value, source = f.default, "default"
        item = {"key": f.key, "title": f.title, "group": f.group, "kind": f.kind, "hint": f.hint, "source": source,
                "options": list(f.options), "low": f.low, "high": f.high}
        if f.kind == "secret":
            item["set"] = bool(value)
        elif f.kind == "list":
            item["value"] = "\n".join(p for p in value.replace("\n", ";").split(";") if p.strip())
        else:
            item["value"] = value
        out.append(item)
    return {"fields": out, "restart": saved != APPLIED.overrides, "file": str(path())}


def save(changes: dict, p: Path | None = None) -> list[str]:
    """Записать изменения: строка — новое значение, None — вернуть значение из .env. Возвращает изменённые ключи."""
    if not isinstance(changes, dict) or not changes:
        raise SettingsError("нечего сохранять")
    target = p or path()
    saved = read(target)
    changed = []
    for key, value in changes.items():
        f = BY_KEY.get(key)
        if f is None:
            raise SettingsError(f"такой настройки нет: {key}")
        if value is None:
            if saved.pop(key, None) is not None:
                changed.append(key)
            continue
        new = clean(f, value)
        if saved.get(key) != new:
            saved[key] = new
            changed.append(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    # файл с ключами — только владельцу машины; пишем во временный и переименовываем, чтобы не оставить половину
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(saved, out, ensure_ascii=False, indent=1, sort_keys=True)
    os.chmod(tmp, 0o600)
    tmp.replace(target)
    return sorted(changed)
