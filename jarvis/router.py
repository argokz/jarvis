"""Быстрый голосовой контур: Haiku отвечает сам или передаёт задачу агенту (Brain)."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator
from datetime import datetime

import anthropic
import httpx

from . import (
    browser, cameras as cameras_mod, camvoice, watching, hichip, mail, music, pc, pricing, printing, registry, scenarios, schedule, tv,
    weather, workstation,
)
from .agent import Brain
from .config import Settings
from .home import READ_ONLY, Home
from .notify import Notifier
from .store import Store, _text

log = logging.getLogger("jarvis.router")

SYSTEM = """Ты — голосовой интерфейс личного ассистента. Тебя слушают, а не читают: отвечай одной–тремя \
короткими фразами разговорным языком пользователя (обычно русским), без списков, разметки, ссылок и \
эмодзи. Числа, даты и сокращения пиши так, чтобы их было удобно произнести. Тебя зовут {name}; без вопроса имя не произноси.

Отвечай сам, если хватает общего знания, контекста разговора или сводки реестра ниже: приветствия, \
простые вопросы и факты, арифметика, вопросы о проектах на уровне сводки.

Всё остальное передавай инструменту delegate — это полноценный агент с доступом к Obsidian-vault \
(заметки, память о пользователе, подробности проектов, журнал){capabilities}. Обязательно делегируй, \
когда нужно что-то записать, запомнить или найти в заметках; узнать о проекте больше, чем есть в \
сводке; вспомнить факты о пользователе{open_hint}. Не выдумывай содержимое заметок, памяти и файлов — \
если не знаешь, делегируй. Перед вызовом delegate скажи короткую фразу вроде «Секунду, посмотрю.» и \
сразу вызывай инструмент. Агент не слышит разговор, поэтому в task сформулируй самодостаточную задачу \
со всем нужным контекстом.

В истории есть и ответы агента из других каналов (чат, Telegram): он получал их своими инструментами — интернетом, заметками, файлами, — а вызовы этих инструментов тебе не показаны. Такие ответы верны: не объявляй их выдуманными и не поправляй себя за них.

Текущее время пользователя указано в квадратных скобках в начале его реплики.
{home}
Сводка реестра проектов:
{registry}
"""

OWN_TOOLS = """
Действие происходит, только когда ты вызываешь инструмент: не говори, что сделал, не вызвав его. Выполняй \
только то, о чём просит последняя реплика. Прошлые просьбы из истории уже выполнены, даже если вызова рядом \
не видно (их выполнял агент или другой канал): не повторяй и не перепроверяй их.
"""

SCHEDULE_HINT = """
Таймеры, напоминания и будильники ставь сам, без delegate: schedule_set — поставить, schedule_list — что \
запланировано, schedule_cancel — отменить, schedule_dismiss — выключить или отложить то, что звенит. \
«Через N минут» — это in_seconds; время суток для at бери из реплики и из текущего времени в квадратных \
скобках. Перед schedule_set, schedule_cancel и schedule_dismiss ничего не говори: подтверждение \
прозвучит само.
"""

PC_HINT = """
Компьютером управляй сам, без delegate: pc_volume — громкость (по умолчанию музыки и видео, твой голос \
она не меняет; общую — target system, только если пользователь так и сказал), \
pc_media — пауза, продолжить, следующий и предыдущий трек, трек сначала, перемотка вперёд и \
назад на секунды, выключить музыку; «громче», «тише» — pc_volume; pc_open_url — открыть сайт \
в браузере; pc_youtube — найти и открыть видео на YouTube в браузере; pc_notify — показать уведомление \
на экране. Устройство не названо — речь о компьютере{other}.
"""
MUSIC_HINT = """
Музыку включай сам инструментом music_play: песня, исполнитель, жанр, «что-нибудь спокойное». Перед \
music_play ничего не говори: что включилось, прозвучит само. pc_youtube — только когда просят видео.
"""
WEATHER_HINT = """
Погоду узнавай сам инструментом weather, без delegate: «какая погода», «нужен ли зонт», «что завтра». Отвечай по его результату одной-двумя фразами. Если город не назван, а weather ответил, что город не задан, — спроси город.
"""
MAIL_HINT = """
Почту проверяй сам инструментом mail_check (только чтение, письма не помечаются прочитанными): action unread — новые непрочитанные, search — поиск по query. Отвечай кратко, без технических заголовков.
"""
TV_HINT = """
Телевизором управляй сам инструментом tv_control, без delegate и без Google Cast: включить и выключить (power_on, power_off), громкость и кнопки пульта (key: vol_up, vol_down, mute, play_pause, home, back, up, down, left, right, ok), открыть приложение (app: YouTube, Кинопоиск, Иви, Qino, Perfect Player, Lampa, VK Видео, Rutube, Okko, Wink), включить телеканал по номеру или названию (channel с number или name: «Первый канал»; «следующий канал» — key ch_up, «предыдущий» — ch_down) найти фильм или сериал в Иви или Кинопоиске и открыть его (search с query и app: «Иви» по умолчанию или «Кинопоиск»; «включи» после этого — key ok), перемотать фильм (key forward, rewind) или найти и включить видео YouTube на экране телевизора (youtube с query). Перед tv_control ничего не говори (кроме status): результат прозвучит сам.
"""
CAMERA_HINT = """
Камерами видеонаблюдения управляй сам инструментом camera, без delegate: «покажи камеру/двор» — show, «влево/вправо/вверх/вниз» — left/right/up/down (по одному шагу на каждое слово; «ещё левее» — снова left), «покажи записи» — recordings, «включи/выключи звук камеры» — sound_on/sound_off, «микрофон камеры» — mic_on/mic_off, «сделай снимок» — snapshot, «ночная подсветка» — night_on/night_off/night_auto, «позиция 2» — preset с number. «На планшете/телефоне» — device. Перед camera ничего не говори: результат прозвучит сам. Что происходит на камере и что было ночью — delegate (агент смотрит кадры).
"""
WATCH_HINT = """
Кино и сериалы на телевизоре — сам инструментом watch, без delegate: «продолжи сериал / последний сериал / продолжи «Название»» — continue (query — название, если назвали); «на какой серии остановились» — where; «что мы смотрели» — history; «что сейчас идёт» — now; «что нового вышло», «новинки фильмов/сериалов» — new (query: «фильмы» или «сериалы»); «посоветуй / что посмотреть» — recommend (query — пожелание); «запомни посмотреть …» — remember; «досмотрели …» — finished; «включи фильм «Название»» — open; «включи фильм с <актёр> / про <тема>» без названия — suggest (query — как сказали), прочитай варианты и жди ответа; ответ («второй», название) — open с точным названием из вариантов. Перед watch ничего не говори: результат прозвучит сам.
"""
WORKSTATION_HINT = """
Приложениями, вкладками браузера, службами и поиском в терминале на компьютере управляй сам: \
pc_browser_tabs — открыть, закрыть, переключить или посмотреть вкладки браузера; \
pc_apps — посмотреть запущенные или установленные программы, запустить (launch) или закрыть (close) приложение; \
pc_services — проверить запущены ли службы (user или system), посмотреть их логи, запустить, перезапустить, \
остановить или добавить новую службу; \
pc_terminal_search — поиск процессов, занятых портов, текста в коде, файлов и логов в терминале.
"""
PC_OTHER = "; инструменты Hass для громкости и воспроизведения — только когда названа колонка или телевизор"

SCENARIO_HINT = """
Сценарии — цепочки действий, которые настроил пользователь. Если последняя реплика по смыслу — название или \
фраза сценария из списка, вызови scenario_run и ничего не говори: сценарий ответит сам. Создать, изменить \
или выключить сценарий — через delegate.

{list}
"""

HOME = """
Умным домом управляй сам, без delegate: инструменты Hass включают, выключают и настраивают устройства, \
homeassistant__GetLiveContext сообщает их текущее состояние и показания датчиков. В name и area передавай \
названия точно как в списке ниже, в именительном падеже. Если в квадратных скобках реплики указана комната \
устройства (например, «комната: Гостиная»), а пользователь не назвал другую комнату («включи свет», «сделай тише»), \
применяй действие именно к этой комнате. Перед действием скажи короткую фразу вроде «Включаю свет в зале.» и \
сразу вызывай инструмент. Нужного устройства в списке нет — так и скажи, ничего не вызывая.

{overview}
"""

DELEGATE = {
    "name": "delegate",
    "description": "Передать задачу полноценному агенту с доступом к заметкам, памяти и файлам. "
                   "Агент вернёт короткий ответ, который будет озвучен пользователю.",
    "eager_input_streaming": True,
    "input_schema": {
        "type": "object",
        "properties": {"task": {"type": "string", "description": "Самодостаточная формулировка задачи."}},
        "required": ["task"],
    },
}

READY = schedule.SPOKEN | {"scenario_run", "music_play", "tv_control", "pc_browser_tabs", "pc_apps", "pc_services",
                           "camera", "watch"}  # результат — фраза, которую остаётся произнести
MAX_ROUNDS = 3  # запросов к модели на одну реплику: своё действие → при необходимости ответ по результату
VOICE_SUFFIX = "\n\n(Голосовой запрос: ответь одной–тремя короткими фразами без разметки — ответ будет озвучен.)"
HISTORY_TURNS = 12
HISTORY_ROWS = HISTORY_TURNS * 4  # записей журнала в истории: реплики, вызовы инструментов и их результаты


def stamp(ts: float, text: str, room: str = "") -> str:
    """Реплика пользователя с её временем (и комнатой микрофона, если задана)."""
    where = f" | комната: {room.strip()}" if room.strip() else ""
    return f"[{datetime.fromtimestamp(ts):%Y-%m-%d %H:%M, %a}{where}] {text}"


ROUTER_TIMEOUT = 20.0
VOICE_LATER_CHARS = 700  # вслух — начало ответа долгой задачи; целиком он в сообщении


class VoiceRouter:
    def __init__(self, settings: Settings, brain: Brain, store: Store, notifier: Notifier,
                 client: anthropic.AsyncAnthropic | None = None, home: Home | None = None,
                 computer: pc.PC | None = None, scheduler: schedule.Scheduler | None = None,
                 scenes: scenarios.Scenarios | None = None, tunes: music.Music | None = None,
                 sky: weather.Weather | None = None, tv: tv.TV | None = None,
                 workstation: workstation.Workstation | None = None, mailbox: mail.Mail | None = None):
        self.s, self.brain, self.store, self.notifier = settings, brain, store, notifier
        self.home = home            # None — дом только через агента (delegate)
        self.computer = computer    # None — громкость и плееры на ПК выключены
        self.ws = workstation       # None — расширенное управление приложениями/вкладками/службами выключено
        self.camera = None          # задаёт ядро: camvoice.CameraVoice — камеры голосом
        self.watch = None           # задаёт ядро: watching.Watching — что смотрим на ТВ
        self.scheduler = scheduler  # None — таймеров, напоминаний и будильников нет
        self.scenes = scenes        # None — сценариев нет
        self.tunes = tunes if tunes is not None and tunes.available else None  # None — музыки нет
        # Погода есть и без своего города: Open-Meteo без ключа, город можно назвать («погода в Караганде»).
        # Иначе такой вопрос уходил агенту и искался в интернете дольше, чем голос ждёт.
        self.sky = sky  # None — погоды нет
        self.tv = tv if tv is not None and tv.enabled else None  # None — телевизора нет
        self.mail = mailbox if mailbox is not None and mailbox.enabled else None  # None — почта не настроена
        self._client = client
        self._background: set[asyncio.Task] = set()
        self._anchor: dict[str, int] = {}  # с какой записи журнала начинается история (см. _window)
        self._warm: tuple[str, float] | None = None  # (отпечаток начала запроса, когда его последний раз читали)
        self._warm_lock = asyncio.Lock()
        self.last_usage: dict[str, int] = {}
        # Сказать вслух результат долгой задачи, когда он готов: async fn(text) -> bool (услышал ли кто-то).
        # Ставит ядро (VoiceService.announce); None — только сообщением.
        self.announce = None

    @property
    def client(self) -> anthropic.AsyncAnthropic:
        if self._client is None:  # ленивое создание: без ключа ядро всё равно стартует
            # без тайм-аута подвисший запрос держит голос до 10 минут (по умолчанию SDK);
            # 20 с — на паузу между фрагментами потока, один повтор — на случайный сбой
            self._client = anthropic.AsyncAnthropic(timeout=ROUTER_TIMEOUT, max_retries=1)
        return self._client

    def system(self, home_overview: str | None = None, scenes: str = "") -> str:
        """home_overview — обзор устройств, когда инструменты дома выданы самому роутеру; scenes — список сценариев."""
        has_open = bool(self.s.open_roots)
        via_agent = home_overview is None and bool(self.s.hass_url and self.s.hass_token)
        caps = [(has_open, "поиску и открытию файлов на компьютере", "найти или открыть файл, документ, таблицу на компьютере"),
                (has_open and printing.available(), "печати файлов", "напечатать файл"),
                (self.s.screen, "снимку экрана компьютера", "посмотреть, прочитать или объяснить то, что сейчас на экране"),
                (self.s.browser and (self.s.browser_dir / browser.CLI).is_file(), "интернету через браузер",
                 "найти и прочитать что-то в интернете, проверить цену, расписание или новости на сайте"),
                (via_agent, "управлению умным домом",
                 "включить, выключить или узнать состояние света, розеток, климата и других устройств в доме"),
                (bool(self.s.notion_token), "страницам Notion", "найти, прочитать или дополнить страницу в Notion"),
                (bool(self.s.calendar and self.s.hass_url and self.s.hass_token), "календарю",
                 "узнать, что запланировано, или добавить встречу в календарь")]
        on = [(c, h) for enabled, c, h in caps if enabled]
        return SYSTEM.format(
            name=self.s.assistant_name,
            capabilities=", а также к " + ", ".join(c for c, _ in on) if on else "",
            open_hint="".join(f"; {h}" for _, h in on),
            home=(OWN_TOOLS if self.scheduler or self.computer or scenes or self.tunes or self.sky or self.tv
                  or self.mail or home_overview is not None else "")
            + (SCHEDULE_HINT if self.scheduler else "")
            + (MUSIC_HINT if self.tunes else "")
            + (WEATHER_HINT if self.sky else "")
            + (MAIL_HINT if self.mail else "")
            + (TV_HINT if self.tv else "")
            + (CAMERA_HINT if self.camera and self.camera.enabled else "")
            + (WATCH_HINT if self.watch and self.watch.enabled else "")
            + (WORKSTATION_HINT if self.ws else "")
            + (SCENARIO_HINT.format(list=scenes) if scenes else "")
            + (PC_HINT.format(other="" if home_overview is None else PC_OTHER) if self.computer else "")
            + ("" if home_overview is None else HOME.format(overview=home_overview.strip())),
            registry=registry.summary(registry.load_projects(self.s.vault)),
        )

    def history(self, user_id: str, own: frozenset[str] | set[str] = frozenset()) -> list[dict]:
        """Последние реплики из журнала всех каналов: разговор общий для Telegram, голоса и API.

        Прошлые вызовы инструментов из набора own восстанавливаются блоками tool_use с их результатами —
        и свои, и те же инструменты у агента (mcp__jarvis__*, mcp__home__*). Без них модель видит
        «Поставил таймер» без вызова и либо начинает так же «делать» словами, либо объявляет, что прошлые
        действия не выполнялись, либо выполняет их повторно; без результатов — что прошлые ответы выдуманы.
        """
        msgs: list[dict] = []
        calls: list[dict] = []  # вызовы после последней реплики пользователя: {"use": блок, "result": блок}
        for row in self._window(user_id):
            if row["kind"].startswith("tool"):
                try:
                    data = json.loads(row["payload"] or "{}")
                except ValueError:  # запись обрезана журналом
                    continue
                name = (row["name"] or "").removeprefix("mcp__jarvis__").removeprefix("mcp__home__")
                if name not in own or not isinstance(data, dict):
                    continue
                if row["kind"] == "tool":
                    use = {"type": "tool_use", "id": f"hist_{row['id']}", "name": name, "input": data}
                    calls.append({"use": use, "result": {"type": "tool_result", "tool_use_id": use["id"],
                                                         "content": "(результат этого вызова в журнале не сохранён)"}})
                    continue
                call = next((c for c in reversed(calls) if c["use"]["name"] == name and "is_saved" not in c), None)
                if call:  # результат относится к последнему вызову этого инструмента
                    call["is_saved"] = True
                    call["result"] = {"type": "tool_result", "tool_use_id": call["use"]["id"],
                                      "content": str(data.get("text") or "(пусто)"),
                                      **({"is_error": True} if data.get("is_error") else {})}
                continue
            role, text = row["kind"], _text(row["payload"])[:1500]
            if not text.strip():
                continue
            if role == "user":
                calls = []
                text = stamp(row["ts"], text)  # тем же видом, каким реплика ушла модели в своём ходе
            elif calls and msgs and msgs[-1]["role"] == "user":
                msgs += [{"role": "assistant", "content": [c["use"] for c in calls]},
                         {"role": "user", "content": [c["result"] for c in calls]}]
                calls = []
            if msgs and msgs[-1]["role"] == role and isinstance(msgs[-1]["content"], str):
                msgs[-1]["content"] += "\n" + text
            else:
                msgs.append({"role": role, "content": text})
        while msgs and not (msgs[0]["role"] == "user" and isinstance(msgs[0]["content"], str)):
            msgs.pop(0)
        while msgs and msgs[-1]["role"] != "assistant":  # следом пойдёт новая реплика пользователя
            msgs.pop()
        return msgs

    def _window(self, user_id: str) -> list[dict]:
        """Записи журнала для истории. Окно растёт от HISTORY_ROWS до двух таких и только потом сдвигается.

        Кэш запросов сравнивает начало запроса байт в байт. Окно «последние N записей» съезжало на каждой
        реплике, начало истории менялось, и вся история оплачивалась заново с наценкой за запись в кэш.
        """
        rows = self.store.dialogue(user_id, HISTORY_ROWS * 2)
        ids = [r["id"] for r in rows]
        if self._anchor.get(user_id) not in ids:
            self._anchor[user_id] = ids[-HISTORY_ROWS] if len(ids) > HISTORY_ROWS else (ids[0] if ids else 0)
        return rows[ids.index(self._anchor[user_id]):] if ids else []

    async def _prefix(self) -> tuple[list[dict], list[dict], set[str], set[str]]:
        """Постоянное начало запроса: подсказка и инструменты. Возвращает (system, tools, own, home_names)."""
        home = await self.home.context() if self.home else None
        home_tools, overview = home or ([], None)
        pc_tools = pc.TOOLS if self.computer else []
        scenes = self.scenes.summary() if self.scenes else ""  # сценариев нет — нет и инструмента
        own_tools = [*(schedule.TOOLS if self.scheduler else []), *([scenarios.RUN_TOOL] if scenes else []),
                     *([self.tunes.tool()] if self.tunes else []), *([weather.TOOL] if self.sky else []),
                     *([mail.TOOL] if self.mail else []),
                     *([tv.TOOL] if self.tv else []), *([camvoice.TOOL] if self.camera and self.camera.enabled else []),
                     *([watching.TOOL] if self.watch and self.watch.enabled else []),
                     *pc_tools, *(workstation.TOOLS if self.ws else []), *home_tools]
        # Инструменты и подсказка меняются редко — отдельная точка кэша: её читает любой следующий ход,
        # даже когда история уже другая. Вторая точка (cache_control запроса) идёт по концу истории.
        mark = {"type": "ephemeral", **({"ttl": "1h"} if self.s.router_cache_ttl == "1h" else {})}
        system = [{"type": "text", "text": self.system(overview, scenes), "cache_control": mark}]
        return system, [DELEGATE, *own_tools], {t["name"] for t in own_tools}, {t["name"] for t in home_tools}

    def _remember_warm(self, system: list[dict], tools: list[dict]) -> None:
        self._warm = (_digest(system, tools), time.monotonic())

    async def prewarm(self, user_id: str = "owner") -> bool:
        """Прогреть кэш, если начало запроса в нём, скорее всего, остыло. True — запрос был отправлен.

        Повод — начало речи или подключение голосового клиента: пока человек договаривает, кэш успевает
        записаться, и первый ответ после долгой паузы не читает ~10 тысяч токенов заново.
        """
        async with self._warm_lock:
            try:
                system, tools, _, _ = await self._prefix()
            except Exception:  # дом недоступен и т. п. — прогрев не нужен ответу
                log.exception("прогрев: не собралось начало запроса")
                return False
            ttl = 3600 if self.s.router_cache_ttl == "1h" else 300
            if self._warm and self._warm[0] == _digest(system, tools) and time.monotonic() - self._warm[1] < ttl - 60:
                return False
            try:
                resp = await self.client.messages.create(
                    model=self.s.router_model, max_tokens=0, system=system, tools=tools,
                    output_config={"effort": self.s.router_effort},
                    messages=[{"role": "user", "content": "."}])
            except (anthropic.APIError, TypeError) as e:
                log.warning("прогрев кэша не удался: %r", e)
                return False
            self._remember_warm(system, tools)
            used = pricing.add({}, getattr(resp, "usage", None))
            self.store.log(user_id, "voice", "prewarm", "", {"cost_usd": pricing.cost(self.s.router_model, used),
                                                             "tokens": used})
            return True

    async def respond(self, user_id: str, text: str, channel: str = "voice", room: str = "") -> AsyncIterator[str]:
        """Отдаёт фрагменты ответа по мере генерации — их сразу можно озвучивать."""
        if refused := pricing.over_daily(self.store, self.s.daily_budget_usd):
            yield refused
            return
        system, tools, own, home_names = await self._prefix()  # own — что роутер выполняет сам
        # delegate — тоже в истории: иначе модель видит свой прошлый ответ «нашёл, записал» без вызова
        # рядом и в следующей реплике объявляет, что ничего не делала
        now = time.time()  # одно время и модели, и журналу: в истории реплика должна выглядеть так же
        messages = self.history(user_id, own | {"delegate"}) + [{"role": "user", "content": stamp(now, text, room)}]
        self.store.log(user_id, channel, "user", payload=text, ts=now)
        spoken: list[str] = []
        used: dict[str, int] = {}  # токены всех запросов этого хода
        try:
            task: str | None = None
            for round_ in range(MAX_ROUNDS):
                last = round_ == MAX_ROUNDS - 1
                if round_ and "".join(spoken).strip():
                    spoken.append(" ")  # фразы разных запросов не должны слипаться
                    yield " "
                try:
                    async with self.client.messages.stream(
                        model=self.s.router_model,
                        max_tokens=2048,
                        system=system,
                        tools=tools,
                        **({"tool_choice": {"type": "none"}} if last else {}),  # последний запрос — только ответ
                        output_config={"effort": self.s.router_effort},
                        cache_control={"type": "ephemeral"},
                        messages=messages,
                    ) as stream:
                        async for event in stream:
                            if event.type == "text" and event.text:
                                spoken.append(event.text)
                                yield event.text
                        final = await stream.get_final_message()
                    pricing.add(used, getattr(final, "usage", None))
                    self._remember_warm(system, tools)
                except ValueError:
                    # ввод инструмента не разобрался как JSON — отдаём агенту исходную реплику
                    task = text
                    break
                except (anthropic.APIError, TypeError) as e:
                    if isinstance(e, TypeError) and "authentication" not in str(e):
                        raise
                    log.error("роутер: ошибка API: %r", e)
                    if getattr(self.s, "local_llm_url", ""):
                        local_reply = await self._local_fallback(
                            user_id, channel, system[0]["text"], messages, tools, own, home_names,
                        )
                        if local_reply:
                            spoken.append(local_reply)
                            yield local_reply
                            return
                    msg = ("Не задан ключ Anthropic API." if isinstance(e, TypeError)
                           else "Не получилось связаться с моделью, попробуйте ещё раз.")
                    spoken.append(msg)
                    yield msg
                    return

                if final.stop_reason == "refusal":
                    msg = "С этим я помочь не могу."
                    spoken.append(msg)
                    yield msg
                    return
                uses = [b for b in final.content if b.type == "tool_use"]
                if uses and final.stop_reason == "max_tokens":  # ввод инструмента мог оборваться
                    task = text
                    break
                calls = [b for b in uses if b.name in own]
                results = [await self._call(user_id, channel, b, home_names) for b in calls]
                delegate = next((b for b in uses if b.name == "delegate"), None)
                if delegate is not None:
                    t = (delegate.input if isinstance(delegate.input, dict) else {}).get("task")
                    task = t.strip() if isinstance(t, str) and t.strip() else text
                    break
                if not calls:
                    break
                acted = not any(self._reads(b, home_names) for b in calls) and not any(r.get("is_error") for r in results)
                if acted:  # действие выполнено и уже объявлено — второй запрос к модели не нужен
                    said = "".join(spoken).strip()
                    # результат таймера, будильника или сценария — готовая фраза
                    ready = " ".join(r["content"] for b, r in zip(calls, results) if b.name in READY)
                    msg = (" " if said and ready else "") + (ready or ("" if said else "Готово."))
                    if msg:
                        spoken.append(msg)
                        yield msg
                    break
                messages += [{"role": "assistant", "content": final.content}, {"role": "user", "content": results}]

            if task:
                if not "".join(spoken).strip():
                    filler = "Секунду. "
                    spoken.append(filler)
                    yield filler
                async for chunk in self._delegate(user_id, task, channel):
                    spoken.append(chunk)
                    yield chunk
        finally:
            # цена и токены — перед текстом: запись журнала обрезается с конца
            spent = {"cost_usd": pricing.cost(self.s.router_model, used), "tokens": used} if any(used.values()) else {}
            self.last_usage = dict(used)  # для замера стадий голосового ответа
            self.store.log(user_id, channel, "assistant", payload={**spent, "text": "".join(spoken).strip()})

    @staticmethod
    def _reads(block, home_names: set[str]) -> bool:
        """По результату вызова модель должна ещё ответить: спросили состояние, нашли видео."""
        if block.name in home_names:
            return block.name in READ_ONLY
        if block.name in schedule.NAMES:
            return block.name not in schedule.SPOKEN
        if block.name in ("scenario_run", "music_play", "camera", "watch"):
            return False
        if block.name == "tv_control":
            args = block.input if isinstance(block.input, dict) else {}
            return args.get("action") == "status"
        if block.name == "weather" or block.name == "mail_check":
            return True
        if block.name in workstation.READ_ACTIONS:
            return workstation.is_read_only(block.name, block.input if isinstance(block.input, dict) else {})
        return pc.needs_answer(block.name, block.input if isinstance(block.input, dict) else {})

    async def _call(self, user_id: str, channel: str, block, home_names: set[str]) -> dict:
        """Выполняет свой инструмент роутера (дом, компьютер, расписание) и пишет вызов в журнал, как агент."""
        args = block.input if isinstance(block.input, dict) else {}
        self.store.log(user_id, channel, "tool", block.name, args)
        if block.name in home_names:
            if block.name not in READ_ONLY:
                self.brain.journal_note(f"умный дом, {block.name}: {args} ({channel})")
            text, is_error = await self.home.call(block.name, args)
        elif block.name in schedule.NAMES:
            try:
                text, is_error = await self.scheduler.call(block.name, args, channel), False
            except schedule.ScheduleError as e:
                text, is_error = str(e), True
        elif block.name == "scenario_run":
            scene = self.scenes.get(str(args.get("name", "")))
            try:
                if scene is None:
                    raise scenarios.ScenarioError(f"нет сценария «{args.get('name', '')}»")
                text, is_error = await self.scenes.execute(scene, channel), False
            except scenarios.ScenarioError as e:
                text, is_error = str(e), True
        elif block.name == "weather":
            try:
                text, is_error = await self.sky.call(args), False
            except weather.WeatherError as e:
                text, is_error = f"Погода недоступна: {e}", True
        elif block.name == "mail_check":
            try:
                text, is_error = await self.mail.call(args), False
            except mail.MailError as e:
                text, is_error = f"Почта недоступна: {e}", True
        elif block.name == "music_play":
            self.brain.journal_note(f"музыка: {args.get('query', '')} ({channel})")
            try:
                text, is_error = await self.tunes.play(args, channel), False
            except music.MusicError as e:
                text, is_error = str(e), True
        elif block.name == "watch":
            if args.get("action") in ("continue", "open"):
                self.brain.journal_note(f"кино: {args.get('action')} {args.get('query') or ''} ({channel})")
            try:
                text, is_error = await self.watch.call(args), False
            except (watching.WatchError, tv.TVError) as e:
                text, is_error = f"Кино: {e}", True
        elif block.name == "camera":
            try:
                text, is_error = await self.camera.call(args, channel), False
            except (cameras_mod.CameraError, hichip.CameraControlError) as e:
                text, is_error = f"Камера: {e}", True
        elif block.name == "tv_control":
            if args.get("action") != "status":
                self.brain.journal_note(f"телевизор: {args.get('action', '')} {args.get('app') or args.get('query') or args.get('key') or ''} ({channel})")
            try:
                text, is_error = await self.tv.call(args), False
            except tv.TVError as e:
                text, is_error = str(e), True
        elif block.name in workstation.READ_ACTIONS:
            if not workstation.is_read_only(block.name, args):
                self.brain.journal_note(f"ПК, {block.name}: {args.get('action') or args.get('kind', '')} {args.get('query') or args.get('unit') or args.get('url', '')} ({channel})")
            try:
                text, is_error = await self.ws.call(block.name, args, channel=channel), False
            except workstation.WorkstationError as e:
                text, is_error = str(e), True
        else:
            if block.name in ("pc_open_url", "pc_youtube"):
                self.brain.journal_note(f"браузер, {block.name}: {args.get('url') or args.get('query', '')} ({channel})")
            try:
                text, is_error = await self.computer.call(block.name, args), False
            except pc.PCError as e:
                text, is_error = str(e), True
        failed = {"is_error": True} if is_error else {}
        # результат — в журнал: по нему модель в следующих ходах видит, что и чем кончилось (см. history)
        self.store.log(user_id, channel, "tool_result", block.name, {"text": text[:1500], **failed})
        return {"type": "tool_result", "tool_use_id": block.id, "content": text, **failed}

    async def _local_fallback(
        self, user_id: str, channel: str, system_text: str, messages: list[dict],
        tools: list[dict], own: set[str], home_names: set[str],
    ) -> str | None:
        """Локальный офлайн-фолбэк через Ollama / OpenAI-совместимый API (`JARVIS_LOCAL_LLM_URL`)."""
        base = str(getattr(self.s, "local_llm_url", "") or "").rstrip("/")
        model = str(getattr(self.s, "local_llm_model", "") or "qwen2.5:7b")
        if not base:
            return None
        oai_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("input_schema") or {"type": "object", "properties": {}},
                },
            }
            for t in tools
            if t.get("name") in own
        ]
        oai_msgs: list[dict] = [{"role": "system", "content": system_text}]
        for m in messages[-10:]:
            if isinstance(m.get("content"), str):
                oai_msgs.append({"role": m["role"], "content": m["content"]})
        try:
            async with httpx.AsyncClient(timeout=ROUTER_TIMEOUT) as client:
                for _ in range(2):
                    payload: dict = {"model": model, "messages": oai_msgs, "temperature": 0.2}
                    if oai_tools:
                        payload["tools"] = oai_tools
                    resp = await client.post(f"{base}/chat/completions", json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    msg = ((data.get("choices") or [{}])[0]).get("message") or {}
                    tcalls = msg.get("tool_calls") or []
                    if not tcalls:
                        return str(msg.get("content") or "").strip() or None
                    oai_msgs.append(msg)
                    ready_parts: list[str] = []
                    needs_more = False
                    for idx, tc in enumerate(tcalls):
                        fn = tc.get("function") or {}
                        name = str(fn.get("name") or "")
                        if name not in own:
                            continue
                        raw_args = fn.get("arguments") or "{}"
                        try:
                            parsed = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                        except (ValueError, TypeError):
                            parsed = {}
                        block = type("_LocalCall", (), {"id": str(tc.get("id") or f"loc_{idx}"), "name": name, "input": parsed})()
                        res = await self._call(user_id, channel, block, home_names)
                        oai_msgs.append({"role": "tool", "tool_call_id": block.id, "content": res["content"]})
                        if self._reads(block, home_names) or res.get("is_error"):
                            needs_more = True
                        elif name in READY:
                            ready_parts.append(res["content"])
                    if not needs_more:
                        spoken = str(msg.get("content") or "").strip()
                        return " ".join(x for x in (spoken, *ready_parts) if x) or "Готово."
            return "Готово."
        except Exception as e:
            log.warning("локальный офлайн-фолбэк (%s) не сработал: %r", base, e)
            return None

    async def _delegate(self, user_id: str, task: str, channel: str) -> AsyncIterator[str]:
        self.store.log(user_id, channel, "tool", "delegate", {"task": task[:1500]})
        busy = getattr(self.brain, "busy", None)
        queued = busy is not None and busy(user_id)
        job = asyncio.create_task(self.brain.ask(user_id, task + VOICE_SUFFIX, channel=f"{channel}-agent"))
        if queued:  # агент занят прошлой задачей: эта встанет следом, ответ придёт, когда будет готов
            said = "Сейчас доделываю прошлое поручение, это возьму следом. " + self._later_where(channel)
            self.store.log(user_id, channel, "tool_result", "delegate", {"text": said})
            yield " " + said
            self._later(job, task, channel)
            return
        try:
            done, _ = await asyncio.wait({job}, timeout=self.s.voice_agent_timeout)
        except asyncio.CancelledError:  # пользователь перебил — агента останавливаем
            job.cancel()
            raise
        if done:
            reply = job.result()
            self.store.log(user_id, channel, "tool_result", "delegate",
                           {"text": reply.text[:1500], **({"is_error": True} if reply.is_error else {})})
            yield " " + reply.text
            return
        self.store.log(user_id, channel, "tool_result", "delegate",
                       {"text": "Агент ещё работает; результат придёт пользователю, когда будет готов."})
        yield " Это займёт больше времени. " + self._later_where(channel)
        self._later(job, task, channel)

    def _speaks(self, channel: str) -> bool:
        return self.announce is not None and channel == "voice"

    def _later_where(self, channel: str) -> str:
        """Что пообещать: скажу вслух, когда будет готово, и продублирую сообщением."""
        where = self.notifier.where() if self.notifier.available else ""
        if self._speaks(channel):
            return "Скажу, когда будет готово" + (f", и продублирую в {where}." if where else ".")
        return f"Пришлю результат в {where}." if where else "Результат будет в журнале и в приложении."

    def _later(self, job: asyncio.Task, task: str, channel: str) -> None:
        self._background.add(job)
        job.add_done_callback(lambda j: self._finished_later(j, task, channel))

    def _finished_later(self, job: asyncio.Task, task: str, channel: str = "") -> None:
        self._background.discard(job)
        if job.cancelled():
            return
        exc = job.exception()
        text = f"Ошибка: {exc}" if exc else job.result().text

        async def deliver():
            if self._speaks(channel):
                with contextlib.suppress(Exception):  # не сказали — сообщение всё равно уйдёт
                    await self.announce(f"Готово. {text[:VOICE_LATER_CHARS]}")
            await self.notifier.send(f"Готово: {task[:100]}\n\n{text}", title="Задача готова")

        t = asyncio.get_running_loop().create_task(deliver())
        self._background.add(t)
        t.add_done_callback(self._background.discard)


def _digest(system: list[dict], tools: list[dict]) -> str:
    """Отпечаток начала запроса: другое начало — другая запись в кэше."""
    return hashlib.sha256(json.dumps([system, tools], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
