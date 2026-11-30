"""Голосовой WebSocket: аудио → STT → роутер → озвучка по фразам.

Протокол (клиент → сервер):
  binary                        — реплика целиком: PCM16 little-endian, моно, 16 кГц (до 30 с)
  {"type": "text", "text": ...} — реплика текстом (отладка, клиенты без микрофона)
  {"type": "cancel"}            — перебивание: остановить текущий ответ
  {"type": "ping"}
  {"type": "subscribe"}         — клиент сам звенит и говорит: присылать ему ring / say / stop;
                                  "followup": true — клиент понимает "followup": false в done
  {"type": "passive"}           — следующая binary-реплика поймана без сигнала к разговору: ответ будет,
                                  только если в ней есть слово активации («Клод, …»), либо это «стоп» /
                                  «отложи» звенящему будильнику, либо фраза сценария, которому обращение
                                  не нужно; остальное — посторонняя речь
  {"type": "dismiss"}           — выключить всё, что звенит (Enter в клиенте)
  {"type": "barge", "turn": n}  — следующая binary-реплика записана, пока звучал ответ на ход n: в ней эхо
                                  ответа и, может быть, обращение («Клод, хватит»). Текущий ответ она не
                                  отменяет — ядро только распознаёт её и отвечает сообщением barge

Сервер → клиент:
  {"type": "hello", "tts": bool, "stt": bool, "sample_rate": int, "wake": [слова активации], "barge": true}
                                  wake пуст — ядро не разбирает обращения в тексте (речь в облаке)
  {"type": "start", "turn": n}                      — начало ответа на реплику
  {"type": "transcript", "turn": n, "text": ...}    — что распознано; "wake": true — в passive-реплике
                                                      было обращение, дальше обычный разговор
  {"type": "wake", "turn": n}                       — в passive-реплике только позвали: слушать команду
  {"type": "ignored", "turn": n, "text": ...}       — passive-реплика без обращения (для отладки)
  {"type": "text", "turn": n, "text": ...}          — очередная фраза ответа
  {"type": "audio", "turn": n, "bytes": k}, затем binary k байт PCM16 моно sample_rate
  {"type": "error", "turn": n, "text": ...}
  {"type": "done", "turn": n}                       — "followup": false — продолжения не слушать: после
                                                      ответа заиграет музыка, и микрофон услышит её
  {"type": "barge", "turn": n, "ignored": true}     — в реплике barge обращения нет
  {"type": "barge", "turn": n, "text": ..., "command": ..., "stop": bool}
                                                    — перебили: клиент отменяет ответ; stop — «хватит»,
                                                      иначе command — новый вопрос («» — только позвали)
По инициативе ядра, только подписанным клиентам (subscribe):
  {"type": "ring", "id": i, "kind": "timer" | "alarm", "text": ...} — звенеть, пока не придёт stop
  {"type": "say", "id": i, "text": ..., "chime": bool}              — напоминание: сигнал и фраза
  {"type": "stop", "id": i}                                         — перестать звенеть
  {"type": "audio", "alert": i, "bytes": k}, затем binary           — фраза к ring или say
Новая реплика во время ответа отменяет старый ответ (как и cancel).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from datetime import datetime

from fastapi import WebSocket

from .music import HOLD_MAX
from .router import VoiceRouter
from .schedule import STT_HINT, ScheduleError
from .speech import MAX_STT_BYTES, SpeechError, SpeechKit
from .wake import WakeWords, is_stop

log = logging.getLogger("jarvis.voice")
IN_RATE = 16000
OWNER = "owner"
# Музыка ассистента молчит, пока он слушает и говорит. Сколько ещё молчать после ответа:
QUIET_GAP = 0.4        # клиент сам не слушает продолжение под музыку — только доиграть ответ
FOLLOWUP_GAP = 6.5     # прочие клиенты ещё 5 секунд слушают продолжение: музыка попала бы в реплику
LISTEN_GAP = 9.0       # позвали по имени: клиент подал сигнал и ждёт команду
SAID_GAP = 7.0         # напоминание: сигнал и фраза
RING_HOLD = 620.0      # будильник звенит не дольше десяти минут

_END = re.compile(r"([.!?…]+[»\")]*)(\s+)")
_MARKUP = re.compile(r"[*_`#>|]+")


class SentenceSplitter:
    """Режет поток текста на фразы, чтобы озвучивать первую, пока генерируется вторая."""

    def __init__(self, soft_limit: int = 220, first_comma: int = 3):
        self.buf = ""
        self.soft_limit = soft_limit
        # Первая фраза режется и по запятой, если до неё не меньше first_comma слов: звук начинается, не
        # дожидаясь, пока модель допишет всё предложение (0 — не резать).
        self.first_comma = first_comma
        self.started = False

    def feed(self, chunk: str) -> list[str]:
        self.buf += chunk
        out = []
        while True:
            m = _END.search(self.buf)
            if m:
                out.append(self.buf[: m.end(1)])
                self.buf = self.buf[m.end():]
                self.started = True
                continue
            if not self.started and self.first_comma:
                comma = next((m.start() for m in re.finditer(", ", self.buf)
                              if len(self.buf[:m.start()].split()) >= self.first_comma), -1)
                if comma > 0:
                    out.append(self.buf[: comma + 1])
                    self.buf = self.buf[comma + 2:]
                    self.started = True
                    continue
            if len(self.buf) > self.soft_limit:  # длинная фраза без точки — режем по запятой/пробелу
                cut = max(self.buf.rfind(", ", 0, self.soft_limit), self.buf.rfind(" ", 0, self.soft_limit))
                if cut > 0:
                    out.append(self.buf[: cut + 1])
                    self.buf = self.buf[cut + 1:]
                    self.started = True
                    continue
            break
        return [s for s in (clean(x) for x in out) if s]

    def flush(self) -> list[str]:
        rest, self.buf = clean(self.buf), ""
        return [rest] if rest else []


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", _MARKUP.sub("", text)).strip()


_QUIET_RE = re.compile(r"^\s*([01]?\d|2[0-3]):([0-5]\d)\s*-\s*([01]?\d|2[0-3]):([0-5]\d)\s*$")


def in_quiet_hours(spec: str, now: datetime | None = None) -> bool:
    """Попадает ли момент now в интервал ЧЧ:ММ-ЧЧ:ММ (включая переход через полночь)."""
    m = _QUIET_RE.match(spec or "")
    if not m:
        return False
    start = int(m[1]) * 60 + int(m[2])
    end = int(m[3]) * 60 + int(m[4])
    if start == end:
        return False
    dt = now or datetime.now()
    cur = dt.hour * 60 + dt.minute
    return (start <= cur < end) if start < end else (cur >= start or cur < end)


class VoiceService:
    def __init__(self, router: VoiceRouter, speech: SpeechKit, scheduler=None, wake: WakeWords | None = None,
                 scenarios=None, player=None, computer=None, duck: float = 0.0, quiet_hours: str = "",
                 mode: str = "normal"):
        self.router, self.speech, self.scheduler, self.scenarios = router, speech, scheduler, scenarios
        self.quiet_hours = quiet_hours
        self.mode = mode
        self.player = player  # music.Player или None: музыка, которую надо заглушать на время разговора
        # pc.PC и во сколько раз приглушать браузеры и плееры (видео), пока ассистент слушает и говорит
        self.computer, self.duck = (computer, duck) if computer is not None and 0 < duck < 1 else (None, 0.0)
        self._release: asyncio.TimerHandle | None = None
        self._unduck_guard: asyncio.TimerHandle | None = None
        self.set_wake(wake)
        self.sessions: set[VoiceSession] = set()  # подписанные клиенты: сами звенят и говорят
        self._jobs: set[asyncio.Task] = set()
        # Куда сообщать, что сейчас происходит в разговоре (окно персонажа): слушает, думает, говорит.
        self.watch = None  # fn(dict) или None

    def set_wake(self, wake: WakeWords | None) -> None:
        """Обращение ищется в тексте каждой услышанной фразы — только когда распознавание своё.

        Новые слова из приложения ставятся сюда же и действуют с первой фразы: клиенты сверяют обращение не сами,
        а по ответам ядра, список в hello им нужен лишь как признак «ядро разбирает обращения».
        """
        self.wake = wake if wake and self.speech.enabled and getattr(self.speech, "local", False) else None

    def _tell(self, state: str, **data) -> None:
        if self.watch is None:
            return
        try:
            self.watch({"type": "voice", "state": state, **data})
        except Exception:  # окно персонажа не должно ломать разговор
            log.exception("событие голоса не отправлено")

    def _mics(self) -> None:
        self._tell("mics", mics=len(self.sessions))

    def is_quiet(self, now: datetime | None = None) -> bool:
        return self.mode in ("night", "focus") or in_quiet_hours(self.quiet_hours, now)

    # --- по инициативе ядра: таймеры, напоминания, будильники ---------------------------------
    async def on_alert(self, event: dict) -> None:
        """Событие планировщика → подписанным клиентам. Фраза синтезируется в фоне."""
        state, item_id = event["state"], event["id"]
        if state in ("stopped", "snoozed"):
            self._resume_music(0.5)
            return await self._broadcast({"type": "stop", "id": item_id})
        if state == "ringing":
            if self.sessions:  # звонок должно быть слышно: музыка молчит, пока его не выключат
                self._hush_music(RING_HOLD)
            await self._broadcast({"type": "ring", "id": item_id, "kind": event["kind"], "text": event["text"]})
        elif state == "said":
            if self.is_quiet():  # в тихие часы напоминание уходит только текстом (Telegram/ntfy/экран)
                return
            if self.sessions:
                self._hush_music()
                self._resume_music(SAID_GAP)
            await self._broadcast({"type": "say", "id": item_id, "text": event["text"], "chime": True})
        else:
            return
        if self.sessions and self.speech.enabled:
            job = asyncio.create_task(self._speak(item_id, event["speech"]))
            self._jobs.add(job)
            job.add_done_callback(self._jobs.discard)

    async def _speak(self, item_id: int, text: str) -> None:
        try:
            pcm = await self.speech.synthesize(text)
        except SpeechError as e:
            return log.warning("TTS: %s", e)
        for session in list(self.sessions):
            with contextlib.suppress(Exception):  # клиент отвалился — уберётся сам в run()
                await session.send_audio(pcm, alert=item_id)

    async def announce(self, text: str, *, urgent: bool = False) -> bool:
        """Фраза по инициативе ядра. False — подписанных клиентов нет или тихие часы (кроме urgent=True)."""
        if not self.sessions or (not urgent and self.is_quiet()):
            return False
        await self._broadcast({"type": "say", "id": 0, "text": text, "chime": urgent})
        if self.speech.enabled:
            await self._speak(0, text)
        return True

    def _hush_music(self, limit: float | None = None) -> None:
        if self.player is None and self.computer is None:
            return
        if self._release:
            self._release.cancel()
            self._release = None
        if self.player is not None:
            self.player.hold(*([limit] if limit else []))
        if self.computer is not None:
            self._job(self.computer.duck(self.duck))
            if self._unduck_guard:
                self._unduck_guard.cancel()
            # как и у музыки: если о разговоре забыли, звук вернётся сам
            self._unduck_guard = asyncio.get_running_loop().call_later(
                limit or HOLD_MAX, lambda: self._job(self.computer.unduck()))

    def _resume_music(self, delay: float) -> None:
        if self.player is None and self.computer is None:
            return
        if self._release:
            self._release.cancel()
        self._release = asyncio.get_running_loop().call_later(delay, self._release_all)

    def _release_all(self) -> None:
        if self.player is not None:
            self.player.release()
        if self.computer is not None:
            if self._unduck_guard:
                self._unduck_guard.cancel()
                self._unduck_guard = None
            self._job(self.computer.unduck())

    def warm(self) -> None:
        """Прогреть кэш быстрой модели в фоне. Ответ его не ждёт; лишний раз роутер ничего не отправит."""
        prewarm = getattr(self.router, "prewarm", None)
        if prewarm is None:
            return

        async def run():
            try:
                await prewarm()
            except Exception:
                log.exception("прогрев кэша")
        self._job(run())

    def _job(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)

    async def _broadcast(self, data: dict) -> None:
        for session in list(self.sessions):
            with contextlib.suppress(Exception):
                await session.send_json(data)

    async def subscribe(self, session: "VoiceSession") -> None:
        self.sessions.add(session)
        self._mics()
        for item in self.scheduler.ringing() if self.scheduler else []:  # уже звенит — догоняем
            await session.send_json({"type": "ring", "id": item["id"], "kind": item["kind"],
                                     "text": self.scheduler.title(item)})

    async def dismiss(self) -> None:
        if self.scheduler:
            with contextlib.suppress(ScheduleError):  # ничего не звенит — нечего и выключать
                await self.scheduler.dismiss(by="voice")

    # --- ход разговора --------------------------------------------------------------------------
    async def run_turn(self, session: "VoiceSession", turn: int, text: str | None, audio: bytes | None,
                       passive: bool = False) -> None:
        """passive — фраза, пойманная без сигнала: отвечаем на обращение и на команду будильнику."""
        await session.send_json({"type": "start", "turn": turn})
        attended = called = False  # обратились к ассистенту; только позвали по имени
        clock = asyncio.get_running_loop().time
        marks: dict[str, float] = {"start": clock()}  # замер стадий: распознавание, модель, синтез
        if audio is not None and not passive:
            self._tell("heard")  # нажали кнопку и сказали — распознаём

        def attend() -> None:
            nonlocal attended
            attended = True
            self._hush_music()

        try:
            if audio is not None:
                if not self.speech.enabled:
                    raise SpeechError("Распознавание речи не настроено: задайте YANDEX_SPEECHKIT_API_KEY.")
                if len(audio) > MAX_STT_BYTES:
                    raise SpeechError("Слишком длинная реплика — до 30 секунд.")
                hint = {"hint": STT_HINT} if self.scheduler and self.scheduler.ringing() else {}
                text = await self.speech.recognize(audio, fmt="lpcm", sample_rate=IN_RATE, **hint)
                marks["stt"] = clock()
                session.heard_at = asyncio.get_running_loop().time()
                if not passive:
                    await session.send_json({"type": "transcript", "turn": turn, "text": text})
            text = (text or "").strip()
            if not text and audio is not None:
                log.info("голос: в записи не распознано ни слова%s", " (фраза без сигнала)" if passive else "")
            quick = await self.scheduler.quick(text) if text and self.scheduler else None
            if quick is not None:  # «стоп» или «отложи» звенящему будильнику — без модели
                if passive:
                    await session.send_json({"type": "transcript", "turn": turn, "text": text})
                attend()
                self._tell("thinking", user=text)
                await self._say(session, turn, quick)
            elif text and not passive:
                attend()
                self._tell("thinking", user=text)
                await self._answer(session, turn, text, marks)
            elif text:
                command = self.wake.match(text) if self.wake else None
                # фраза сценария, которому обращение по имени не нужно («спокойной ночи»)
                bare = self.scenarios.match(text, bare=True) if self.wake and self.scenarios and command is None else None
                if bare is not None:
                    await session.send_json({"type": "transcript", "turn": turn, "text": text, "wake": True})
                    attend()
                    self._tell("thinking", user=text)
                    await self._answer(session, turn, text)
                elif command is None:
                    # в журнал службы: без этого не понять, почему ассистент «не услышал» (имя не разобрано)
                    log.info("голос: фраза без обращения, пропускаю: «%s»", text[:120])
                    await session.send_json({"type": "ignored", "turn": turn, "text": text})
                elif not command:  # только позвали — клиент подаст сигнал и запишет команду
                    log.info("голос: позвали по имени, жду команду")
                    attend()
                    called = True
                    self._tell("listening", user=text)
                    await session.send_json({"type": "wake", "turn": turn})
                else:
                    await session.send_json({"type": "transcript", "turn": turn, "text": text, "wake": True})
                    quick = await self.scheduler.quick(command) if self.scheduler else None
                    attend()  # после quick: выключенный звонок сам отпускает музыку, а нам ещё отвечать
                    self._tell("thinking", user=command)
                    if quick is not None:  # «Клод, стоп» звенящему будильнику — тоже без модели
                        await self._say(session, turn, quick)
                    else:
                        await self._answer(session, turn, command, marks)
        except asyncio.CancelledError:
            raise
        except SpeechError as e:
            self._tell("error", text=str(e))
            await session.send_json({"type": "error", "turn": turn, "text": str(e)})
        except Exception as e:
            log.exception("ошибка голосового хода")
            self._tell("error", text=f"Ошибка: {e}")
            await session.send_json({"type": "error", "turn": turn, "text": f"Ошибка: {e}"})
        finally:
            if attended and not called:  # ответ отправлен: персонаж договорит, пока клиент доигрывает звук
                self._tell("idle", after=round(session.audio_left(), 2))
            elif audio is not None and not passive and not attended:
                self._tell("idle", after=0)  # нажали кнопку, но ничего не сказали
            resumes = attended and self.player is not None and self.player.state == "playing"
            if attended:  # музыка продолжит, когда клиент доиграет ответ и перестанет слушать
                gap = LISTEN_GAP if called else QUIET_GAP if session.quiet_followup else FOLLOWUP_GAP
                self._resume_music(session.audio_left() + gap)
        await session.send_json({"type": "done", "turn": turn, **({"followup": False} if resumes and not called else {})})

    async def barge(self, session: "VoiceSession", turn: int, audio: bytes) -> None:
        """Фраза, услышанная во время ответа. Ответ отменяет клиент — и только если обратились по имени."""
        command = text = None
        if self.wake and self.speech.enabled and len(audio) <= MAX_STT_BYTES:
            try:
                text = await self.speech.recognize(audio, fmt="lpcm", sample_rate=IN_RATE)
            except SpeechError as e:
                log.warning("перебивание: %s", e)
            else:
                command = self.wake.barge(text or "", session.said)
        if command is None:
            await session.send_json({"type": "barge", "turn": turn, "ignored": True, "text": text or ""})
            return
        await session.send_json({"type": "barge", "turn": turn, "text": text, "command": command,
                                 "stop": is_stop(command)})

    async def _say(self, session: "VoiceSession", turn: int, phrase: str) -> None:
        self._tell("speaking", text=phrase)
        await session.send_json({"type": "text", "turn": turn, "text": phrase})
        if self.speech.enabled:
            await session.send_audio(await self.speech.synthesize(phrase), turn=turn)

    async def _answer(self, session: "VoiceSession", turn: int, text: str, marks: dict | None = None) -> None:
        queue: asyncio.Queue = asyncio.Queue()
        synth: list[asyncio.Task] = []
        clock = asyncio.get_running_loop().time
        marks = marks if marks is not None else {"start": clock()}
        marks["model"] = clock()

        async def sender():
            while (item := await queue.get()) is not None:
                phrase, job = item
                self._tell("speaking", text=phrase)
                await session.send_json({"type": "text", "turn": turn, "text": phrase})
                if job is None:
                    continue
                try:
                    pcm = await job
                except SpeechError as e:
                    log.warning("TTS: %s", e)
                    continue
                marks.setdefault("audio", clock())
                await session.send_audio(pcm, turn=turn)

        def put(phrase: str):
            job = asyncio.create_task(self.speech.synthesize(phrase)) if self.speech.enabled else None
            if job:
                synth.append(job)
            queue.put_nowait((phrase, job))

        splitter = SentenceSplitter()
        out = asyncio.create_task(sender())
        scene = self.scenarios.match(text) if self.scenarios else None  # фраза сценария — без модели
        extra = {"room": session.room} if session.room else {}
        source = (self.scenarios.respond(OWNER, scene, "voice", text) if scene
                  else self.router.respond(OWNER, text, channel="voice", **extra))
        try:
            async for chunk in source:
                if chunk.strip():
                    marks.setdefault("text", clock())
                for phrase in splitter.feed(chunk):
                    put(phrase)
                if out.done():  # отправка упала — дальше генерировать незачем
                    break
            for phrase in splitter.flush():
                put(phrase)
            queue.put_nowait(None)
            await out
            self._log_timing(marks, scene is not None)
        finally:
            for t in [out, *synth]:
                if not t.done():
                    t.cancel()
            for t in [out, *synth]:
                with contextlib.suppress(BaseException):
                    await t

    def _log_timing(self, marks: dict, scene: bool) -> None:
        """Сколько заняла каждая стадия, в мс: распознавание, модель до первого слова, синтез первой фразы."""
        ms = lambda a, b: round((marks[b] - marks[a]) * 1000) if a in marks and b in marks else None  # noqa: E731
        used = {} if scene else getattr(self.router, "last_usage", {}) or {}
        data = {"stt_ms": ms("start", "stt"), "model_ms": ms("model", "text"), "tts_ms": ms("text", "audio"),
                "total_ms": ms("start", "audio"),
                "cache": "сценарий" if scene else ("тёплый" if used.get("cache_read_input_tokens")
                                                   and not used.get("cache_creation_input_tokens") else
                                                   "записан" if used.get("cache_creation_input_tokens") else "нет")}
        log.info("голос: распознавание %s мс, модель %s мс, синтез %s мс, всего %s мс, кэш %s",
                 data["stt_ms"], data["model_ms"], data["tts_ms"], data["total_ms"], data["cache"])
        store = getattr(self.router, "store", None)
        if store is not None:
            store.log(OWNER, "voice", "timing", "", data)


class VoiceSession:
    def __init__(self, ws: WebSocket, service: VoiceService):
        self.ws, self.service = ws, service
        self.turn = 0
        self.room = ""             # комната устройства («Гостиная», «Спальня») для команд без уточнения комнаты
        self.task: asyncio.Task | None = None
        self.passive_next = False  # клиент предупредил: следующая реплика — без слова активации
        self.quiet_followup = False  # клиент не слушает продолжение, если done пришёл с "followup": false
        self.audio_until = 0.0     # когда клиент доиграет отправленный ему ответ (время цикла событий)
        self.barge_next: int | None = None  # следующая реплика записана во время ответа на этот ход
        self.said = ""             # текст текущего ответа: его эхо в перебивании — не обращение
        self._barges: asyncio.Queue | None = None
        self._barge_task: asyncio.Task | None = None
        # замер хода: когда пришла фраза, когда распознана; первый звук пишется в журнал
        self.started_at = self.heard_at = 0.0
        self._timed = 0
        self._lock = asyncio.Lock()

    async def send_json(self, data: dict) -> None:
        if data.get("type") == "text" and data.get("turn") == self.turn:
            self.said = f"{self.said} {data.get('text', '')}"[-2000:]
        async with self._lock:
            await self.ws.send_text(json.dumps(data, ensure_ascii=False))

    async def send_audio(self, pcm: bytes, turn: int | None = None, alert: int | None = None) -> None:
        """Звук ответа на ход turn либо фраза к сработавшей записи alert."""
        head = {"type": "audio", **({"alert": alert} if turn is None else {"turn": turn}), "bytes": len(pcm)}
        now = asyncio.get_running_loop().time()
        if turn is not None and turn == self.turn and self._timed != turn:
            self._timed = turn
            stt = f", распознавание {self.heard_at - self.started_at:.2f} с" if self.heard_at >= self.started_at else ""
            log.info("ход %d: первый звук через %.2f с после фразы%s", turn, now - self.started_at, stt)
        self.audio_until = max(self.audio_until, now) + len(pcm) / 2 / max(1, self.service.speech.tts_rate)
        async with self._lock:  # заголовок и данные должны идти подряд
            await self.ws.send_text(json.dumps(head))
            await self.ws.send_bytes(pcm)

    def audio_left(self) -> float:
        return max(0.0, self.audio_until - asyncio.get_running_loop().time())

    async def run(self) -> None:
        sp = self.service.speech
        wake = self.service.wake.phrases if self.service.wake else []
        await self.send_json({"type": "hello", "tts": sp.enabled, "stt": sp.enabled, "sample_rate": sp.tts_rate,
                              "wake": wake, "barge": True})
        self.service.warm()
        try:
            while True:
                msg = await self.ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None and self.barge_next is not None:
                    turn, self.barge_next = self.barge_next, None
                    self._barge(turn, msg["bytes"])
                    continue
                if msg.get("bytes") is not None:
                    passive, self.passive_next = self.passive_next, False
                    await self._start(audio=msg["bytes"], passive=passive)
                    continue
                try:
                    data = json.loads(msg.get("text") or "")
                except ValueError:
                    await self.send_json({"type": "error", "text": "ожидался JSON"})
                    continue
                kind = data.get("type")
                if kind == "text" and str(data.get("text", "")).strip():
                    if isinstance(data.get("room"), str):
                        self.room = data["room"].strip()[:60]
                    await self._start(text=str(data["text"]))
                elif kind == "room":
                    self.room = str(data.get("room") or "").strip()[:60]
                elif kind == "cancel":
                    await self._cancel()
                elif kind == "ping":
                    await self.send_json({"type": "pong"})
                elif kind == "warm":  # клиент услышал начало речи: пока человек говорит, греем кэш модели
                    self.service.warm()
                elif kind == "subscribe":
                    if isinstance(data.get("room"), str):
                        self.room = data["room"].strip()[:60]
                    self.quiet_followup = data.get("followup") is True
                    await self.service.subscribe(self)
                elif kind == "passive":
                    self.passive_next = True
                elif kind == "barge":
                    self.barge_next = int(data.get("turn") or 0)
                elif kind == "dismiss":
                    await self.service.dismiss()
        finally:
            if self in self.service.sessions:
                self.service.sessions.discard(self)
                self.service._mics()
            if self._barge_task is not None:
                self._barge_task.cancel()
            await self._cancel()

    def _barge(self, turn: int, audio: bytes) -> None:
        """Перебивания распознаются по очереди и не мешают текущему ответу."""
        if self._barges is None:
            self._barges = asyncio.Queue(maxsize=4)

            async def work():
                while True:
                    t, pcm = await self._barges.get()
                    try:
                        await self.service.barge(self, t, pcm)
                    except Exception:
                        log.exception("перебивание")

            self._barge_task = asyncio.create_task(work())
        with contextlib.suppress(asyncio.QueueFull):  # не успеваем — старые куски ответа не важны
            self._barges.put_nowait((turn, audio))

    async def _cancel(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.task
        self.task = None

    async def _start(self, text: str | None = None, audio: bytes | None = None, passive: bool = False) -> None:
        await self._cancel()
        self.turn += 1
        self.said = ""
        self.started_at, self.heard_at = asyncio.get_running_loop().time(), -1.0
        self.task = asyncio.create_task(self.service.run_turn(self, self.turn, text, audio, passive))
