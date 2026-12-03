"""Настройки ядра. Всё читается из переменных окружения (.env)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from . import overrides, wake

load_dotenv()
overrides.apply()  # настройки, сохранённые из приложения (data/settings.json), перекрывают .env


def _paths(raw: str) -> tuple[Path, ...]:
    """Список папок через «;» (в путях Windows есть «:», поэтому не он)."""
    return tuple(Path(x.strip()).expanduser().resolve() for x in raw.replace("\n", ";").split(";") if x.strip())


def _items(raw: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in raw.replace("\n", ";").split(";") if x.strip())


def _on(name: str, default: str = "") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def _num(name: str, default: float) -> float:
    """Число из окружения; пусто или не число — значение по умолчанию."""
    try:
        return float(os.getenv(name, "").strip().replace(",", ".") or default)
    except ValueError:
        return default


def _ids(raw: str) -> frozenset[int]:
    return frozenset(int(x) for x in raw.replace(";", ",").split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    vault: Path = field(default_factory=lambda: Path(os.getenv("JARVIS_VAULT", "./vault")).expanduser().resolve())
    db: Path = field(default_factory=lambda: Path(os.getenv("JARVIS_DB", "./data/jarvis.db")).expanduser().resolve())
    # Идентификаторы моделей — только в конфиге, не в коде.
    model: str = field(default_factory=lambda: os.getenv("JARVIS_MODEL", "claude-sonnet-5-5"))
    effort: str = field(default_factory=lambda: os.getenv("JARVIS_EFFORT", "medium"))
    max_turns: int = field(default_factory=lambda: int(os.getenv("JARVIS_MAX_TURNS", "30")))
    max_budget_usd: float = field(default_factory=lambda: float(os.getenv("JARVIS_MAX_BUDGET_USD", "1.0")))
    # Потолок расходов за день на агента и быструю модель вместе (0 — без потолка): защита от цикла,
    # который часами гоняет модель
    daily_budget_usd: float = field(default_factory=lambda: float(os.getenv("JARVIS_DAILY_BUDGET_USD", "10")))
    agent_soft_usd: float = field(default_factory=lambda: _num("JARVIS_AGENT_SOFT_USD", 0.0))
    mode: str = field(default_factory=lambda: os.getenv("JARVIS_MODE", "normal").strip() or "normal")
    daily_digest_at: str = field(default_factory=lambda: os.getenv("JARVIS_DAILY_DIGEST_AT", "").strip())
    # Пауза в разговоре, после которой агент начинает новую сессию (минуты; 0 — не начинать). Кэш запроса живёт
    # пять минут: после паузы вся накопленная переписка оплачивается заново, и чем длиннее сессия, тем дороже ход.
    session_idle: float = field(default_factory=lambda: float(os.getenv("JARVIS_SESSION_IDLE_MIN", "30")) * 60)
    # Клиенты
    api_token: str = field(default_factory=lambda: os.getenv("JARVIS_API_TOKEN", ""))
    # Токен «простого» профиля (гости, дети, планшет на стене): видит и переключает только устройства,
    # открытые ассистенту; чата, настроек и журнала у него нет. Пусто — профиля нет.
    simple_token: str = field(default_factory=lambda: os.getenv("JARVIS_SIMPLE_TOKEN", "").strip())
    telegram_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", ""))
    telegram_allowed: frozenset[int] = field(default_factory=lambda: _ids(os.getenv("TELEGRAM_ALLOWED_IDS", "")))
    # Интеграции
    github_token: str = field(default_factory=lambda: os.getenv("GITHUB_TOKEN", ""))
    # Умный дом: MCP-сервер Home Assistant; видит только сущности, открытые для Assist
    hass_url: str = field(default_factory=lambda: os.getenv("HASS_URL", "").rstrip("/"))
    hass_token: str = field(default_factory=lambda: os.getenv("HASS_TOKEN", ""))
    # /api/mcp/assist — только Assist (открытые сущности); /api/mcp — все API, включая вызов любых служб
    hass_mcp_path: str = field(default_factory=lambda: os.getenv("HASS_MCP_PATH", "/api/mcp/assist"))
    # Календари Home Assistant (Google Calendar подключается интеграцией HA): 0 — выключить
    calendar: bool = field(default_factory=lambda: os.getenv("JARVIS_CALENDAR", "1").strip().lower()
                           not in ("", "0", "false", "no", "off"))
    calendar_default: str = field(default_factory=lambda: os.getenv("JARVIS_CALENDAR_DEFAULT", ""))
    # Пока ассистент слушает и говорит, звук браузеров и плееров — в столько раз тише (0 или 1 — не трогать)
    media_duck: float = field(default_factory=lambda: float(os.getenv("JARVIS_MEDIA_DUCK", "0.3") or 0))
    # Сколько хранить в кэше постоянное начало запроса быстрой модели: 1h — дольше тёплый после паузы
    # (запись в 2 раза дороже ввода), 5m — как раньше (в 1,25 раза)
    router_cache_ttl: str = field(default_factory=lambda: "5m" if os.getenv("JARVIS_ROUTER_CACHE_TTL", "1h")
                                  .strip().lower() == "5m" else "1h")
    # Notion: токен внутренней интеграции и страница, под которой создавать новые
    notion_token: str = field(default_factory=lambda: os.getenv("NOTION_TOKEN", ""))
    notion_parent: str = field(default_factory=lambda: os.getenv("NOTION_PARENT_PAGE", ""))
    # Речь: свои серверы (если заданы URL) или Yandex SpeechKit — см. speech.make_speech
    stt_url: str = field(default_factory=lambda: os.getenv("JARVIS_STT_URL", ""))
    stt_model: str = field(default_factory=lambda: os.getenv("JARVIS_STT_MODEL", ""))
    tts_url: str = field(default_factory=lambda: os.getenv("JARVIS_TTS_URL", ""))
    tts_voice: str = field(default_factory=lambda: os.getenv("JARVIS_TTS_VOICE", ""))
    tts_model: str = field(default_factory=lambda: os.getenv("JARVIS_TTS_MODEL", ""))
    tts_rate: int = field(default_factory=lambda: int(os.getenv("JARVIS_TTS_RATE", "22050")))
    # Слова активации по распознанному тексту (через запятую); работают только со своим STT
    wake_words: str = field(default_factory=lambda: os.getenv("JARVIS_WAKE_WORDS", "джарвис"))
    # Тихие часы (например, «23:00-08:00»): фоновые реплики и напоминания идут текстом, без озвучки вслух
    quiet_hours: str = field(default_factory=lambda: os.getenv("JARVIS_QUIET_HOURS", "").strip())

    @property
    def wake_list(self) -> list[str]:
        """Слова активации списком; пусто или одни знаки — «джарвис», иначе голос не откликался бы ни на что."""
        return [" ".join(re.findall(r"\w+", p)) for p in wake.parse(self.wake_words)] or list(wake.DEFAULT)

    @property
    def assistant_name(self) -> str:
        """Как ассистента зовут: первое слово активации."""
        first = self.wake_list[0]
        return first[:1].upper() + first[1:]

    def rename(self, wake_words: str) -> None:
        """Новые слова активации из приложения — сразу, без перезапуска ядра.

        Settings неизменяемы, но имя читают все (голос, агент, Telegram, сводка) через этот общий объект,
        поэтому меняется только это поле и только отсюда.
        """
        object.__setattr__(self, "wake_words", wake_words)
    speech_lang: str = field(default_factory=lambda: os.getenv(
        "JARVIS_SPEECH_LANG", os.getenv("YANDEX_SPEECHKIT_LANG", "ru-RU")))
    speechkit_key: str = field(default_factory=lambda: os.getenv("YANDEX_SPEECHKIT_API_KEY", ""))
    speechkit_voice: str = field(default_factory=lambda: os.getenv("YANDEX_SPEECHKIT_VOICE", "alena"))
    speechkit_tts_rate: int = field(default_factory=lambda: int(os.getenv("YANDEX_SPEECHKIT_TTS_RATE", "48000")))
    speechkit_folder: str = field(default_factory=lambda: os.getenv("YANDEX_FOLDER_ID", ""))
    # Push через ntfy (self-hosted или ntfy.sh); приложение ntfy работает на Android без GMS
    ntfy_url: str = field(default_factory=lambda: os.getenv("NTFY_URL", ""))
    ntfy_topic: str = field(default_factory=lambda: os.getenv("NTFY_TOPIC", ""))
    ntfy_token: str = field(default_factory=lambda: os.getenv("NTFY_TOKEN", ""))
    # Откуда браузерным клиентам можно ходить в API (Tauri и dev-сервер Vite — по умолчанию)
    cors_origins: tuple[str, ...] = field(default_factory=lambda: tuple(x.strip() for x in os.getenv(
        "JARVIS_CORS_ORIGINS",
        "http://localhost:5173,tauri://localhost,http://tauri.localhost,https://tauri.localhost",
    ).split(",") if x.strip()))
    # Голос: быстрый контур
    router_model: str = field(default_factory=lambda: os.getenv("JARVIS_ROUTER_MODEL", "claude-haiku-5-5"))
    router_effort: str = field(default_factory=lambda: os.getenv("JARVIS_ROUTER_EFFORT", "low"))
    voice_agent_timeout: float = field(default_factory=lambda: float(os.getenv("JARVIS_VOICE_AGENT_TIMEOUT", "25")))
    # Предел одного хода агента: зависший ход держит очередь голоса, Telegram и чата
    agent_turn_timeout: float = field(default_factory=lambda: float(os.getenv("JARVIS_AGENT_TURN_TIMEOUT", "600")))
    # Громкость и плееры на ПК, где запущено ядро (wpctl, MPRIS); по умолчанию выключено
    pc_control: bool = field(default_factory=lambda: os.getenv("JARVIS_PC_CONTROL", "").strip().lower()
                             in ("1", "true", "yes", "on"))
    # Снимок экрана для агента («что у меня на экране?»); по умолчанию выключено
    screen: bool = field(default_factory=lambda: os.getenv("JARVIS_SCREEN", "").strip().lower()
                         in ("1", "true", "yes", "on"))
    # Браузер для агента (Playwright MCP, ставится отдельно в browser_dir); по умолчанию выключено
    browser: bool = field(default_factory=lambda: os.getenv("JARVIS_BROWSER", "").strip().lower()
                          in ("1", "true", "yes", "on"))
    browser_dir: Path = field(default_factory=lambda: Path(
        os.getenv("JARVIS_BROWSER_DIR", "").strip() or "~/.local/share/jarvis/browser").expanduser())
    # Модель помощника, который ходит по сайтам; пусто — быстрая модель роутера
    browser_model: str = field(default_factory=lambda: os.getenv("JARVIS_BROWSER_MODEL", "").strip())
    browser_headless: bool = field(default_factory=lambda: os.getenv("JARVIS_BROWSER_HEADLESS", "").strip().lower()
                                   in ("1", "true", "yes", "on"))
    # Адрес поиска, к которому помощник дописывает запрос; пусто — Bing
    browser_search: str = field(default_factory=lambda: os.getenv("JARVIS_BROWSER_SEARCH", "").strip())
    browser_budget_usd: float = field(default_factory=lambda: float(os.getenv("JARVIS_BROWSER_BUDGET_USD", "0.3")))
    # Принтер для print_file; пусто — системный по умолчанию
    printer: str = field(default_factory=lambda: os.getenv("JARVIS_PRINTER", "").strip())
    # Музыка: на ПК ядра (нужен JARVIS_PC_CONTROL) — YouTube и, если задан токен, Яндекс Музыка;
    # на Яндекс Станции — через Home Assistant (плеер ищется сам, либо JARVIS_STATION_ENTITY)
    music_source: str = field(default_factory=lambda: os.getenv("JARVIS_MUSIC_SOURCE", "").strip().lower())
    yandex_music_token: str = field(default_factory=lambda: os.getenv("YANDEX_MUSIC_TOKEN", "").strip())
    station_entity: str = field(default_factory=lambda: os.getenv("JARVIS_STATION_ENTITY", "").strip())
    tv_entity: str = field(default_factory=lambda: os.getenv("JARVIS_TV_ENTITY", "").strip())
    # Адрес телевизора для ADB (отладка по сети): так приложения открываются по пакету, а каналы — по номеру
    tv_adb: str = field(default_factory=lambda: os.getenv("JARVIS_TV_ADB", "").strip())
    # Android-устройства по ADB, которыми управляет ассистент: «Планшет=100.x.y.z:5555; Телефон=…»
    android: str = field(default_factory=lambda: os.getenv("JARVIS_ANDROID", "").strip())
    # IP-камеры по RTSP: «Улица=rtsp://user:pass@192.168.0.93:554/11; …» — смотрит только владелец
    cameras: str = field(default_factory=lambda: os.getenv("JARVIS_CAMERAS", "").strip())
    record_gb: float = field(default_factory=lambda: float(os.getenv("JARVIS_RECORD_GB", "30") or 30))   # место под записи камер
    camera_summary_at: str = field(default_factory=lambda: os.getenv("JARVIS_CAMERA_SUMMARY_AT", "08:00").strip())
    # Ссылка на плейлист M3U, открытый в Perfect Player: по нему каналы включаются по названию
    tv_playlist: str = field(default_factory=lambda: os.getenv("JARVIS_TV_PLAYLIST", "").strip())
    # Погода (Open-Meteo, без ключа): город названием или «широта, долгота»; пусто — погоды нет
    weather_place: str = field(default_factory=lambda: os.getenv("JARVIS_WEATHER_PLACE", "").strip())
    # Живые состояния на вкладке «Дом»: ядро держит подписку на изменения в Home Assistant
    home_live: bool = field(default_factory=lambda: os.getenv("JARVIS_HOME_LIVE", "1").strip().lower()
                            in ("1", "true", "yes", "on"))
    confirm_entities: tuple[str, ...] = field(default_factory=lambda: _items(os.getenv("JARVIS_CONFIRM_ENTITIES", "")))
    door_alert_min: float = field(default_factory=lambda: _num("JARVIS_DOOR_ALERT_MIN", 15.0))
    # Пауза медиа при звонке на ПК и датчики ПК в Home Assistant (callwatch.py)
    call_pause: bool = field(default_factory=lambda: os.getenv("JARVIS_CALL_PAUSE", "").strip().lower()
                             in ("1", "true", "yes", "on"))
    call_apps: str = field(default_factory=lambda: os.getenv("JARVIS_CALL_APPS", "").strip())
    hass_pc_sensors: bool = field(default_factory=lambda: os.getenv("JARVIS_HASS_PC_SENSORS", "").strip().lower()
                                  in ("1", "true", "yes", "on"))
    webhook_token: str = field(default_factory=lambda: os.getenv("JARVIS_WEBHOOK_TOKEN", "").strip())
    extra_mcp: tuple[str, ...] = field(default_factory=lambda: _items(os.getenv("JARVIS_EXTRA_MCP", "")))
    # Локальный офлайн-фолбэк для быстрых команд (Ollama / llama.cpp OpenAI-совместимый API, напр. http://127.0.0.1:11434/v1)
    local_llm_url: str = field(default_factory=lambda: os.getenv("JARVIS_LOCAL_LLM_URL", "").strip().rstrip("/"))
    local_llm_model: str = field(default_factory=lambda: os.getenv("JARVIS_LOCAL_LLM_MODEL", "qwen2.5:7b").strip())
    # Почта только на чтение (IMAP SSL)
    imap_host: str = field(default_factory=lambda: os.getenv("JARVIS_IMAP_HOST", "").strip())
    imap_port: int = field(default_factory=lambda: int(os.getenv("JARVIS_IMAP_PORT", "993") or 993))
    imap_user: str = field(default_factory=lambda: os.getenv("JARVIS_IMAP_USER", "").strip())
    imap_password: str = field(default_factory=lambda: os.getenv("JARVIS_IMAP_PASSWORD", "").strip())
    # Сторож: раз в столько минут опрашивать серверы речи и Home Assistant и сообщать о поломке (0 — не опрашивать)
    watch_min: float = field(default_factory=lambda: float(os.getenv("JARVIS_WATCH_MIN", "5") or 0))
    # Резервная копия vault и базы: папка (пусто — не делать), сколько архивов хранить, раз во сколько часов
    backup_dir: Path | None = field(default_factory=lambda: (
        Path(os.getenv("JARVIS_BACKUP_DIR", "").strip()).expanduser().resolve()
        if os.getenv("JARVIS_BACKUP_DIR", "").strip() else None))
    backup_keep: int = field(default_factory=lambda: int(os.getenv("JARVIS_BACKUP_KEEP", "14") or 14))
    backup_hours: float = field(default_factory=lambda: float(os.getenv("JARVIS_BACKUP_HOURS", "24") or 24))
    # Папки на ПК, где агенту разрешено искать и открывать файлы (пусто = выключено)
    open_roots: tuple[Path, ...] = field(default_factory=lambda: _paths(os.getenv("JARVIS_OPEN_ROOTS", "")))
    # Claude Code в репозиториях проектов (coderun.py). Выключено, пока владелец не включит и не пройдёт проба песочницы
    code_enabled: bool = field(default_factory=lambda: _on("JARVIS_CODE_ENABLED", "0"))
    code_roots: tuple[Path, ...] = field(default_factory=lambda: _paths(os.getenv("JARVIS_CODE_ROOTS", "~/projects")))
    # Отдельный корень для копий запусков: не внутри ~/projects и не в ~/.local/share/jarvis (там данные ядра)
    runs_dir: Path = field(default_factory=lambda: Path(
        os.getenv("JARVIS_RUNS_DIR", "").strip() or "~/.local/share/jarvis-runs").expanduser().resolve())
    code_model: str = field(default_factory=lambda: os.getenv("JARVIS_CODE_MODEL", "").strip()
                            or os.getenv("JARVIS_MODEL", "claude-sonnet-5-5"))
    code_budget_usd: float = field(default_factory=lambda: _num("JARVIS_CODE_BUDGET_USD", 2.0))
    code_budget_max: float = field(default_factory=lambda: _num("JARVIS_CODE_BUDGET_MAX", 5.0))
    code_max_turns: int = field(default_factory=lambda: int(_num("JARVIS_CODE_MAX_TURNS", 60)))
    code_wall_min: float = field(default_factory=lambda: _num("JARVIS_CODE_WALL_MIN", 45))
    code_daily_usd: float = field(default_factory=lambda: _num("JARVIS_CODE_DAILY_USD", 10.0))
    code_parallel: int = field(default_factory=lambda: int(_num("JARVIS_CODE_PARALLEL", 1)))
    code_keep: int = field(default_factory=lambda: int(_num("JARVIS_CODE_KEEP", 10)))
    code_review_h: float = field(default_factory=lambda: _num("JARVIS_CODE_REVIEW_H", 12))
    # Откуда можно ответить «да» на коммит без push (push и PR — только из приложения): app, telegram
    code_ship_approvers: frozenset[str] = field(default_factory=lambda: frozenset(
        x.strip() for x in os.getenv("JARVIS_CODE_SHIP_APPROVERS", "app").split(",")
        if x.strip() in ("app", "telegram")) | {"app"})
