"""Gateway: один API для всех клиентов. Запуск: uv run uvicorn jarvis.api:app"""
from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import dataclasses
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import (
    android as android_mod, lan as lan_mod, callwatch, cameras as cameras_mod, camvoice as camvoice_mod, hichip, intercom as intercom_mod,
    music_app, music_tv, mail as mail_mod, memory as memory_mod, music,
    overrides, pc, people as people_mod, pricing, recorder as recorder_mod, registry, sentry as sentry_mod,
    vision as vision_mod, watching as watching_mod,
    rules as rules_mod, screen as screen_mod, search as vault_search, tv, weather, workstation,
)
from .access import ROLES, Access, AccessError
from .agent import Brain
from .coderun import CodeError, CodeRunner
from .backup import Backup
from .clientlog import ClientLog
from .config import Settings
from .confirm import Confirmations
from .events import EventBus
from .home import Home, needs_confirm as home_needs_confirm
from .homepanel import Panel, PanelError, resident_view, service_call, simple_view
from .notify import Notifier
from .router import VoiceRouter
from .scenarios import ScenarioError, Scenarios, owner_only
from .schedule import ScheduleError, Scheduler
from .speech import SpeechError, make_speech, pcm_to_wav
from .status import Status, Watch
from .store import COST, Store, _text
from .voice import VoiceService, VoiceSession
from .wake import WakeWords

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("jarvis")


class HideToken(logging.Filter):
    """uvicorn пишет в журнал адрес WebSocket целиком, а браузеры передают токен в ?token= — вырезаем его."""
    TOKEN = re.compile(r"(token=)[^&\s\"']+")

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        if "token=" in text:
            record.msg, record.args = self.TOKEN.sub(r"\1***", text), ()
        return True


for _name in ("uvicorn.error", "uvicorn.access"):
    logging.getLogger(_name).addFilter(HideToken())
WEB_DIST = Path(__file__).resolve().parent.parent / "app" / "dist"

settings = Settings()
store = Store(settings.db)
access = Access(store.db)
bus = EventBus()
notifier = Notifier(settings.ntfy_url, settings.ntfy_topic, settings.ntfy_token)
notifier.focus_mode = lambda: settings.mode == "focus"
confirms = Confirmations(bus, notifier, store)
scheduler = Scheduler(store, notifier, bus)
brain = Brain(settings, store, confirms, scheduler=scheduler)
scheduler.journal = brain.journal_note
speech = make_speech(settings)
home = Home(settings.hass_url, settings.hass_token, settings.hass_mcp_path)
home.confirm_rules = lambda: settings.confirm_entities


async def _confirm_home_tool(tool_name: str, args: dict) -> bool:
    what = ", ".join(str(args[k]) for k in ("name", "entity_id", "area") if args.get(k)) or tool_name
    return await confirms.ask(
        f"Подтвердить действие в доме: {what}?",
        json.dumps({"tool": tool_name, **args}, ensure_ascii=False),
        timeout=120.0,
        channel="home",
    )


home.confirm = _confirm_home_tool
# Музыка: на этом ПК — YouTube и Яндекс Музыка (если разрешено управление ПК), на Станции — через HA
tunes = music.Music(
    sources=[music.YouTube(), music.Yandex(settings.yandex_music_token)] if settings.pc_control else [],
    station=music.Station(settings.hass_url, settings.hass_token, settings.station_entity),
    default=settings.music_source or ("yandex" if settings.yandex_music_token else "youtube"),
    level_file=settings.db.parent / "music_volume.json")
library = music_app.Library(tunes)      # музыка в приложении: что играет, кнопки, волна, плейлисты, поиск
computer = pc.PC(player=tunes.player) if settings.pc_control else None
ws_mgr = (
    workstation.Workstation(
        search_roots=(*settings.open_roots, *settings.code_roots, settings.vault),
        confirm=confirms,
        sessions_file=settings.db.parent / "tab_sessions.json",
    )
    if settings.pc_control else None
)
television = (tv.TV(settings.hass_url, settings.hass_token, settings.tv_entity, adb=settings.tv_adb,
                    playlist=settings.tv_playlist)
              if settings.hass_url and settings.hass_token else None)
music_streams = music_tv.Streams()        # ключи на потоки треков для телевизора и устройств
if television is not None and television.adb is not None:
    tunes.player.tv_out = music_tv.TvOut(television.adb, streams=music_streams)   # музыка и на ТВ (через VLC)
if tunes.station is not None:
    tunes.player.sinks["station"] = music_tv.StationOut(tunes.station)          # и на Яндекс Станции
tunes.restore()     # что играло до перезапуска ядра — та же очередь и секунда, на паузе
mailbox = mail_mod.Mail(settings.imap_host, settings.imap_user, settings.imap_password, settings.imap_port)
sky = weather.Weather(settings.weather_place)  # пустой город — погоды нет
scenarios = Scenarios(settings.vault, store, home=home, computer=computer, scheduler=scheduler, brain=brain,
                      notifier=notifier, confirm=confirms, tunes=tunes, sky=sky, tv=television,
                      calendars=brain.calendars, mode_fn=lambda: settings.mode, mailbox=mailbox)
scenarios.journal = brain.journal_note
brain.scenes, brain.computer, brain.tunes, brain.sky, brain.tv, brain.workstation = (
    scenarios, computer, tunes, sky, television, ws_mgr,
)
droid = android_mod.Android(settings.android)  # планшет и телефон по ADB; пусто — инструментов нет
brain.android = droid
cams = cameras_mod.Cameras(settings.db.parent / "cameras.json", pc=cameras_mod.PcCamera(), events=bus.publish,
                          ip=cameras_mod.parse_ip_cameras(settings.cameras))
brain.cameras = cams
recorder = recorder_mod.Recorder(settings.db.parent / "recordings", cap_bytes=int(settings.record_gb * 1024**3),
                                 probe=cameras_mod.probe, notify=bus.publish)
brain.recorder = recorder


def record_plan() -> dict[str, tuple[str, str, str]]:
    """Что писать: у HiChip пишем облегчённый поток /12, кадр события — из основного /11."""
    out = {}
    for c in cams.ip.values():
        if c.path in ("/11", "/12"):
            out[c.id] = (c.name, dataclasses.replace(c, path="/12").url, dataclasses.replace(c, path="/11").url)
        else:
            out[c.id] = (c.name, c.url, c.url)
    for sid, feed in cams.feeds.items():
        if sid.startswith("ip-"):                     # из .env — адрес как есть
            out[sid] = (cams.sources[sid].name, feed.url, feed.url)
    return out


def frames_plan() -> dict[str, tuple[str, object]]:
    """Камеры ПК и устройств, которые владелец включил на запись: кадры — тот же поток, что для просмотра."""
    return {sid: (name, (lambda sid=sid: cams.follow(sid))) for sid, name in cams.record_names().items()}


def replan_frames() -> None:
    with contextlib.suppress(RuntimeError):
        recorder.configure_frames(frames_plan())


cams.on_register = recorder.kick       # устройство вернулось — запись продолжается сразу


async def ask_vision(prompt: str, images: list[tuple[str, bytes]]) -> str:
    """Дешёвая модель смотрит кадры событий (утренняя сводка); расход — в общий учёт."""
    import anthropic
    content: list[dict] = []
    for label, jpg in images:
        content += [{"type": "text", "text": label},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.b64encode(jpg).decode()}}]
    content.append({"type": "text", "text": prompt})
    resp = await anthropic.AsyncAnthropic(timeout=60, max_retries=1).messages.create(
        model=settings.router_model, max_tokens=500, messages=[{"role": "user", "content": content}])
    used = pricing.add({}, getattr(resp, "usage", None))
    store.log("owner", "camera", "summary", "", {"cost_usd": pricing.cost(settings.router_model, used)})
    return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")


camera_summary = recorder_mod.Summary(recorder, ask_vision, lambda text: notifier.send(text, title="Камеры"),
                                      at_fn=lambda: settings.camera_summary_at)
scheduler.hooks += [recorder.tick, camera_summary.tick]
camvoice = camvoice_mod.CameraVoice(cams, recorder, bus.publish)   # камеры голосом: роутер, агент, кнопки


async def _wake_tv_app() -> bool:
    """Открыть Jarvis на телевизоре (по ADB), чтобы показать там камеру или записи. True — пришлось запускать."""
    adb = television.adb if television is not None else None
    if adb is None:
        return False
    top = await adb.top_package()
    if top == "com.argokz.jarvis":
        return False
    await adb.shell("am", "start", "-n", "com.argokz.jarvis/.MainActivity")
    return True


camvoice.wake_tv = _wake_tv_app


async def ask_content(content: list[dict]) -> str:
    """Узнавание по фото: дешёвая модель, расход — в общий учёт."""
    import anthropic
    resp = await anthropic.AsyncAnthropic(timeout=60, max_retries=1).messages.create(
        model=settings.router_model, max_tokens=300, messages=[{"role": "user", "content": content}])
    used = pricing.add({}, getattr(resp, "usage", None))
    store.log("owner", "camera", "identify", "", {"cost_usd": pricing.cost(settings.router_model, used)})
    return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")


people = people_mod.People(settings.db.parent / "people")
sentry = sentry_mod.Sentry(vision_mod.Vision(settings.db.parent / "models"), people, recorder, cams, ask_content,
                           lambda text: notifier.send(text, title="Камеры"), bus.publish,
                           settings.db.parent / "sentry.json")
recorder.on_event = sentry.on_event   # событие с кадром → кто там (детектор, узнавание, уведомление)
recorder.on_scan = sentry.scan         # пока событие идёт — ещё кадры, чтобы поймать человека целиком
recorder.send_photos = notifier.send_photos
recorder.sentry = sentry


async def ask_text(prompt: str) -> str:
    """Подбор фильмов и сериалов: дешёвая модель, расход — в общий учёт."""
    import anthropic
    resp = await anthropic.AsyncAnthropic(timeout=90, max_retries=1).messages.create(
        model=settings.router_model, max_tokens=1500, messages=[{"role": "user", "content": prompt}])
    used = pricing.add({}, getattr(resp, "usage", None))
    store.log("owner", "watch", "recommend", "", {"cost_usd": pricing.cost(settings.router_model, used)})
    return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")


cinema = watching_mod.Watching(store, settings.vault, television, ask_text,
                              lambda text: notifier.send(text, title="Кино"), bus.publish,
                              data=settings.db.parent / "watch_recs.json")
if television is not None:
    television.notify = lambda text: notifier.send(text, title="Телевизор")
scheduler.hooks.append(cinema.tick)     # раз в полминуты: что идёт на телевизоре
intercom = intercom_mod.Intercom()       # разговор между своими устройствами (звук только пересылается)
# музыка и на самих устройствах с открытым приложением (они же — участники «Разговора»)
tunes.player.devices = lambda: {p.id: p.name for p in intercom.peers.values()}
tunes.player.device_sink = lambda dev, name: music_tv.DeviceOut(dev, name, bus.publish, music_streams)
recorder.camvoice = camvoice
router = VoiceRouter(settings, brain, store, notifier, home=home, computer=computer, scheduler=scheduler,
                     scenes=scenarios, tunes=tunes, sky=sky, tv=television, workstation=ws_mgr, mailbox=mailbox)
voice = VoiceService(router, speech, scheduler, WakeWords(settings.wake_list), scenarios,
                     player=tunes.player if tunes.sources else None, computer=computer,
                     duck=settings.media_duck, quiet_hours=settings.quiet_hours, mode=settings.mode)
brain.watch = cinema
router.watch = cinema             # «продолжи сериал», «где остановились»
router.camera = camvoice          # «влево», «покажи камеру» — быстрым путём, без агента
router.announce = voice.announce  # результат долгой задачи — вслух, когда готов
scenarios.announce = voice.announce
scheduler.sinks.append(voice.on_alert)
scheduler.has_voice = lambda: bool(voice.sessions)
scheduler.hooks.append(scenarios.tick)
panel = Panel(settings.hass_url, settings.hass_token)
panel.state_hooks.append(sentry.on_state)   # датчик присутствия → кадр с привязанных камер
panel.changed = home.invalidate  # открыли ассистенту, переименовали, дали имя для голоса — голос видит это сразу
brain.panel, brain.announce = panel, voice.announce
home_rules = rules_mod.HomeRules(
    store, bus, notifier=notifier, announce=voice.announce, door_min_fn=lambda: settings.door_alert_min,
)
daily_digest = memory_mod.DailyDigest(settings.vault, store, at_fn=lambda: settings.daily_digest_at)
call_watch = callwatch.CallWatch(
    computer=computer, tv=television, player=tunes.player if tunes.sources else None,
    hass_url=settings.hass_url, hass_token=settings.hass_token, station_entity=settings.station_entity,
    pause_fn=lambda: settings.call_pause, sensors_fn=lambda: settings.hass_pc_sensors,
    apps_fn=lambda: settings.call_apps, bus=bus, store=store,
)
scheduler.hooks.append(home_rules.tick)
scheduler.hooks.append(daily_digest.tick)


def _on_home_live(ev: dict) -> None:
    bus.publish(ev)
    if isinstance(ev.get("item"), dict):
        asyncio.get_running_loop().create_task(home_rules.inspect_item(ev["item"]))
backup = Backup(settings.vault, settings.db, settings.backup_dir, settings.backup_keep, settings.backup_hours)
status = Status(settings, store, speech, home, tunes, scenarios, scheduler, voice, notifier, web=brain.web,
                backup=backup, workstation=ws_mgr, tv=television)
watch = Watch(status, notifier, bus, interval=settings.watch_min * 60)
# Claude Code в проектах: запуски только от владельца из приложения; коммит и push — после его «да»
runner = CodeRunner(settings, store, bus, confirms, settings.vault, brain.journal_note)
voice.watch = bus.publish  # окно персонажа видит, что сейчас в разговоре (только владелец — см. events_ws)
brain.stream = bus.publish  # живой поток ответа и вызовов инструментов агента в чат владельца
client_log = ClientLog(settings.db.parent / "logs" / "client.jsonl")


def journal_event(entry: dict) -> dict:
    chat = entry["kind"] in ("user", "assistant")
    raw = entry["payload"] or ""
    text = _text(raw) if chat else raw[:300]
    out = {"type": "journal", "id": entry["id"], "ts": entry["ts"], "channel": entry["channel"],
           "kind": entry["kind"], "name": entry["name"], "text": text}
    if entry["kind"] == "assistant" and (found := COST.search(raw)):
        cost = float(found[1])
        if cost > 0:
            out["cost_usd"] = cost
    return out


store.listeners.append(lambda e: bus.publish(journal_event(e)))


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = None
    clock = asyncio.create_task(scheduler.run())
    recorder.configure(record_plan())   # запись камер — с запуском ядра
    recorder.configure_frames(frames_plan())
    if settings.telegram_token:
        from .telegram_bot import build

        bot, dp = build(settings, brain, speech, confirms, scheduler, scenarios, tunes=tunes, computer=computer,
                        tv=television, panel=panel, workstation=ws_mgr, store=store)
        notifier.use_telegram(bot, settings.telegram_allowed)
        task = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
        log.info("Telegram-бот запущен, разрешённые id: %s", sorted(settings.telegram_allowed) or "НЕТ")
    else:
        log.info("TELEGRAM_BOT_TOKEN не задан — бот выключен")
    log.info("push через ntfy: %s", "включён" if notifier.ntfy else "выключен")
    side = [asyncio.create_task(watch.run())] if settings.watch_min > 0 else []
    if backup.enabled:
        side.append(asyncio.create_task(backup.run()))
    if panel.enabled and settings.home_live:
        side.append(asyncio.create_task(panel.live(_on_home_live)))
    if computer is not None:
        side.append(asyncio.create_task(call_watch.run()))
    log.info("сторож: %s; резервная копия: %s", f"раз в {settings.watch_min:g} мин" if side and settings.watch_min > 0
             else "выключен", backup.target or "выключена")
    await runner.recover()  # оборванные запуски — interrupted, карточки на проверке — заново
    log.info("Claude Code в проектах: %s", "доступен" if runner.available()[0] else runner.available()[1])
    yield
    await runner.close()
    tunes.player.stop()  # иначе ffplay доиграет очередь уже без ядра
    clock.cancel()
    for job in side:
        job.cancel()
    if task:
        task.cancel()


app = FastAPI(title="Jarvis core", lifespan=lifespan)
app.add_middleware(lan_mod.OnlyHome)     # ядро слушает и домашнюю сеть, но отвечает только своим сетям
app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["*"],
                   allow_headers=["Authorization", "Content-Type", "X-Jarvis-Token"])
if WEB_DIST.is_dir():  # веб-клиент: тот же, что в Tauri; удобно открыть с телефона по HTTPS Tailscale
    app.mount("/app", StaticFiles(directory=WEB_DIST, html=True), name="app")


OWNER = {"role": "owner", "name": "владелец", "id": 0, "key": "owner"}


def _same(authorization: str, token: str) -> bool:
    return bool(token) and hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode())


def who_of(authorization: str) -> dict | None:
    """Кто пришёл: владелец (токен из .env), простой профиль из .env или тот, кому владелец выдал доступ.

    Возвращает {"role", "name", "id", "key"}; key — под ним действие пишется в журнал. None — никто.
    """
    if _same(authorization, settings.api_token):
        return OWNER
    if _same(authorization, settings.simple_token):
        return {"role": "simple", "name": "простой профиль", "id": -1, "key": "simple"}
    token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
    found = access.authenticate(token) if token else None
    return {**found, "key": f"{found['role']}:{found['id']}"} if found else None


def role_of(authorization: str) -> str | None:
    who = who_of(authorization)
    return who["role"] if who else None


def token_ok(authorization: str) -> bool:
    return role_of(authorization) == "owner"


def member(*roles: str):
    """Зависимость: владелец всегда, остальные — если их роль в roles. 401 — ничей токен, 403 — чужая роль.

    Асинхронная намеренно: синхронную FastAPI выполняет в пуле потоков, и параллельные запросы читали бы
    одно соединение SQLite из разных потоков — один из них получал 401 с верным токеном.
    """
    async def check(authorization: str = Header(default="")) -> dict:
        if not settings.api_token:
            raise HTTPException(503, "JARVIS_API_TOKEN не задан — HTTP API выключен")
        who = who_of(authorization)
        if who is None:
            raise HTTPException(401, "неверный токен")
        if who["role"] != "owner" and who["role"] not in roles:
            raise HTTPException(403, "этому профилю это недоступно")
        return who
    return check


_owner_only = member()


async def auth(authorization: str = Header(default="")) -> str:
    """Только владелец."""
    await _owner_only(authorization)
    return "owner"


auth_any = member("resident", "simple")   # любой, кому дан доступ
household = member("resident")           # владелец и жильцы

# открытые ленты событий тех, кому выдан доступ: при отзыве их закрываем сразу
live: dict[int, set[WebSocket]] = {}


WS_AUTH_TIMEOUT = 5.0


async def ws_auth(ws: WebSocket, roles: tuple[str, ...] = ("owner",)) -> dict | None:
    """Авторизация WebSocket: по заголовку Authorization / ?token= при открытии, либо первым сообщением {type:'auth', token}."""
    if not settings.api_token:
        await ws.close(code=4401)
        return None
    if "authorization" in ws.headers or "token" in ws.query_params:
        header = ws.headers.get("authorization") or f"Bearer {ws.query_params.get('token', '')}"
        who = who_of(header)
        if who is None or who["role"] not in roles:
            await ws.close(code=4401)
            return None
        await ws.accept()
        return who
    await ws.accept()
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=WS_AUTH_TIMEOUT)
        msg = json.loads(raw)
    except (TimeoutError, WebSocketDisconnect, ValueError, KeyError, RuntimeError):
        with contextlib.suppress(Exception):
            await ws.close(code=4401)
        return None
    if not isinstance(msg, dict) or msg.get("type") != "auth" or not isinstance(msg.get("token"), str):
        await ws.close(code=4401)
        return None
    who = who_of(f"Bearer {msg['token'].strip()}")
    if who is None or who["role"] not in roles:
        await ws.close(code=4401)
        return None
    return who


class AttachmentIn(BaseModel):
    name: str
    mime: str = ""
    data: str


class ChatIn(BaseModel):
    text: str = ""
    channel: str = "api"
    attachments: list[AttachmentIn] = []


class ConfirmIn(BaseModel):
    approve: bool


class SnoozeIn(BaseModel):
    minutes: int = 10


class EnabledIn(BaseModel):
    enabled: bool


class HomeActIn(BaseModel):
    action: str
    value: float | None = None


class ExposeIn(BaseModel):
    exposed: bool


class FlowIn(BaseModel):
    data: dict = {}


class SettingsIn(BaseModel):
    changes: dict[str, str | None]


class InviteIn(BaseModel):
    name: str
    role: str


class RedeemIn(BaseModel):
    code: str


class SayIn(BaseModel):
    text: str


class RemoteKeyIn(BaseModel):
    command: str
    repeats: int = 1


class RemoteAppIn(BaseModel):
    app: str


class DeviceIn(BaseModel):
    name: str | None = None
    area_id: str | None = None
    new_area: str | None = None
    aliases: list[str] | None = None


class PhrasesIn(BaseModel):
    phrases: list[str]
    without_name: bool | None = None


class ScenarioIn(BaseModel):
    name: str
    phrases: list[str] = []
    schedule: str = ""
    steps: list = []
    without_name: bool = False


@app.get("/")
async def root():
    return RedirectResponse("/app/") if WEB_DIST.is_dir() else {"ok": True, "docs": "/docs"}


@app.get("/health")
async def health():
    return {"ok": True, "model": settings.model, "vault": str(settings.vault)}


@app.get("/status")
async def status_get(user: str = Depends(auth)):
    """Что умеет ассистент и что из этого сейчас работает — для экрана «Функции»."""
    return await status.collect()


class SpeechPreviewIn(BaseModel):
    text: str = ""
    voice: str = ""


@app.post("/status/speech")
async def status_speech(user: str = Depends(auth)):
    """Проверка речи без микрофона: фраза синтезируется и распознаётся обратно."""
    return await status.speech_check()


@app.post("/speech/preview")
async def speech_preview(body: SpeechPreviewIn, user: str = Depends(auth)):
    """Прослушать выбранный голос TTS: возвращает WAV PCM16 моно."""
    if not speech.enabled:
        raise HTTPException(503, "синтез речи не настроен")
    phrase = (body.text.strip() or f"Привет! Я {settings.assistant_name}, ваш домашний ассистент.")[:300]
    try:
        pcm = await speech.synthesize(phrase, voice=body.voice.strip())
    except SpeechError as e:
        raise HTTPException(502, str(e)) from e
    return Response(content=pcm_to_wav(pcm, speech.tts_rate), media_type="audio/wav")


class ModeIn(BaseModel):
    mode: str


@app.get("/mode")
async def mode_get(user: str = Depends(auth)):
    return {"mode": settings.mode, "modes": list(overrides.MODES)}


@app.post("/mode")
async def mode_post(body: ModeIn, user: str = Depends(auth)):
    m = body.mode.strip().lower()
    if m not in overrides.MODES:
        raise HTTPException(400, f"неизвестный режим: {m}")
    with contextlib.suppress(Exception):
        overrides.save({"JARVIS_MODE": m})
    object.__setattr__(settings, "mode", m)
    voice.mode = m
    store.log(user, "app", "tool", "mode_set", {"mode": m})
    bus.publish({"type": "mode", "mode": m})
    return {"ok": True, "mode": m}


@app.post("/chat")
async def chat(body: ChatIn, user: str = Depends(auth)):
    if not body.text.strip() and not body.attachments:
        raise HTTPException(400, "пустое сообщение")
    if not body.attachments:
        scene = await scenarios.handle(user, body.text, body.channel)  # фраза сценария — без модели
        if scene is not None:
            return {"text": scene, "session_id": None, "cost_usd": None, "is_error": False}
        if (
            settings.agent_soft_usd > 0
            and pricing.over_daily(store, settings.agent_soft_usd)
            and not pricing.over_daily(store, settings.daily_budget_usd)
        ):
            fast_reply = "".join([c async for c in router.respond(user, body.text, channel=body.channel)]).strip()
            note = "\n\n_(Мягкий дневной лимит агента исчерпан — ответила быстрая модель)_"
            return {"text": (fast_reply or "Готово.") + note, "session_id": None, "cost_usd": None, "is_error": False}
    try:
        files = [a.model_dump() for a in body.attachments] if body.attachments else None
        r = await brain.ask(user, body.text, channel=body.channel, attachments=files)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"text": r.text, "session_id": r.session_id, "cost_usd": r.cost_usd, "is_error": r.is_error}


@app.post("/chat/cancel")
async def chat_cancel(user: str = Depends(auth)):
    """Остановить идущий ход агента."""
    return {"ok": True, "cancelled": brain.cancel(user)}


@app.post("/session/new")
async def session_new(user: str = Depends(auth)):
    brain.new_session(user)
    return {"ok": True}


@app.get("/messages")
async def messages(limit: int = 100, user: str = Depends(auth)):
    return store.messages(user, min(limit, 500))


@app.get("/projects")
async def projects(user: str = Depends(auth)):
    return runner.annotate(registry.load_projects(settings.vault))


@app.get("/journal")
async def journal(limit: int = 50, user: str = Depends(auth)):
    return [journal_event(e) for e in store.recent(min(limit, 500))]


@app.get("/voice/timings")
async def voice_timings(limit: int = 50, user: str = Depends(auth)):
    """Сколько занимает голосовой ответ: медианы по стадиям за последние limit ответов и сами замеры."""
    return store.timings(min(max(limit, 1), 500))


class PcSinkIn(BaseModel):
    sink_id: str


class PcPowerIn(BaseModel):
    action: str  # "lock" | "suspend"


class PcTabIn(BaseModel):
    action: str  # "open" | "close" | "activate" | "reload" | "read" | "save_session" | "restore_session" | "delete_session"
    url: str = ""
    tab_id: str = ""
    query: str = ""
    session: str = ""
    close_saved: bool = False


class PcHotkeyIn(BaseModel):
    binding: str = "<Super>j"


class PcAppIn(BaseModel):
    action: str  # "launch" | "close"
    query: str


class PcServiceIn(BaseModel):
    action: str  # "start" | "stop" | "restart" | "enable" | "disable" | "create" | "remove"
    unit: str
    exec_start: str = ""
    workdir: str = ""
    description: str = ""
    autostart: bool = True


class PcTerminalSearchIn(BaseModel):
    kind: str  # "processes" | "ports" | "text" | "files" | "logs"
    query: str = ""
    path: str = ""


def _ws_mgr() -> workstation.Workstation:
    if ws_mgr is None:
        raise HTTPException(409, "управление компьютером выключено (включите JARVIS_PC_CONTROL в настройках)")
    return ws_mgr


@app.get("/pc/tabs")
async def pc_tabs_get(user: str = Depends(auth)):
    return await _ws_mgr().list_tabs()


@app.get("/pc/tabs/sessions")
async def pc_tab_sessions_get(user: str = Depends(auth)):
    return await asyncio.to_thread(_ws_mgr().list_tab_sessions)


@app.post("/pc/tabs")
async def pc_tabs_post(body: PcTabIn, user: str = Depends(auth)):
    mgr = _ws_mgr()
    act = body.action.strip().lower()
    try:
        if act == "open":
            res = await mgr.open_tab(body.url)
        elif act == "close":
            res = await mgr.close_tabs(body.tab_id, body.query)
        elif act in ("activate", "reload"):
            res = await mgr.activate_tab(body.tab_id, body.query, reload=(act == "reload"))
        elif act == "read":
            res = await mgr.read_tab(body.tab_id, body.query, body.url)
        elif act == "save_session":
            res = await mgr.save_tab_session(body.session, body.query, body.close_saved)
        elif act == "restore_session":
            res = await mgr.restore_tab_session(body.session)
        elif act == "delete_session":
            res = await asyncio.to_thread(mgr.delete_tab_session, body.session)
        else:
            raise HTTPException(400, f"неизвестное действие: {act}")
    except (workstation.WorkstationError, pc.PCError) as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "pc_browser_tabs", body.model_dump(exclude_defaults=True))
    return res


@app.get("/pc/hotkey")
async def pc_hotkey_get(user: str = Depends(auth)):
    if ws_mgr is None:
        return {"supported": False, "configured": False, "binding": ""}
    return await ws_mgr.quick_hotkey_status()


@app.post("/pc/hotkey")
async def pc_hotkey_post(body: PcHotkeyIn, user: str = Depends(auth)):
    try:
        res = await _ws_mgr().setup_quick_hotkey(body.binding)
    except workstation.WorkstationError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "pc_hotkey", {"binding": body.binding})
    return res


@app.post("/pc/screenshot")
async def pc_screenshot_post(user: str = Depends(auth)):
    """Захватить снимок экрана через XDG Portal для Быстрого окна или чата."""
    if not settings.screen:
        raise HTTPException(409, "снимок экрана выключен (включите JARVIS_SCREEN=1 в настройках)")
    try:
        data, mime = await screen_mod.Screen().capture()
    except screen_mod.ScreenError as e:
        raise HTTPException(400, str(e)) from e
    ext = "jpg" if "jpeg" in mime else "png"
    store.log(user, "app", "tool", "pc_screenshot", {"mime": mime, "bytes": len(data)})
    return {"name": f"screen.{ext}", "mime": mime, "data": base64.b64encode(data).decode()}


@app.get("/pc/apps")
async def pc_apps_get(kind: str = "running", q: str = "", user: str = Depends(auth)):
    mgr = _ws_mgr()
    if kind == "installed":
        return await asyncio.to_thread(mgr.installed_apps, q)
    apps = await asyncio.to_thread(mgr.running_apps)
    if q.strip():
        low = q.strip().lower()
        apps = [a for a in apps if low in a["name"].lower() or low in a["key"].lower()]
    return apps


@app.post("/pc/apps")
async def pc_apps_post(body: PcAppIn, user: str = Depends(auth)):
    mgr = _ws_mgr()
    act = body.action.strip().lower()
    try:
        if act == "launch":
            res = await asyncio.to_thread(mgr.launch_app, body.query)
        elif act == "close":
            res = await asyncio.to_thread(mgr.close_app, body.query)
        else:
            raise HTTPException(400, f"неизвестное действие: {act}")
    except workstation.WorkstationError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "pc_apps", {"action": act, "query": body.query})
    return res


@app.get("/pc/services")
async def pc_services_get(scope: str = "user", q: str = "", user: str = Depends(auth)):
    return await _ws_mgr().list_services(scope=scope, query=q)


@app.get("/pc/services/{unit}/logs")
async def pc_service_logs_get(unit: str, scope: str = "user", lines: int = 50, user: str = Depends(auth)):
    try:
        text = await _ws_mgr().service_logs(unit, scope=scope, lines=lines)
    except workstation.WorkstationError as e:
        raise HTTPException(400, str(e)) from e
    return {"unit": unit, "logs": text}


@app.post("/pc/services")
async def pc_services_post(body: PcServiceIn, user: str = Depends(auth)):
    mgr = _ws_mgr()
    act = body.action.strip().lower()
    try:
        if act in ("start", "stop", "restart", "enable", "disable"):
            res = await mgr.control_service(body.unit, act)
        elif act == "create":
            res = await mgr.create_service(body.unit, body.exec_start, body.workdir, body.description, body.autostart)
        elif act == "remove":
            res = await mgr.remove_service(body.unit)
        else:
            raise HTTPException(400, f"неизвестное действие со службой: {act}")
    except workstation.WorkstationError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "pc_services", {"action": act, "unit": body.unit})
    return res


@app.post("/pc/terminal-search")
async def pc_terminal_search_post(body: PcTerminalSearchIn, user: str = Depends(auth)):
    try:
        res = await _ws_mgr().terminal_search(body.kind, body.query, body.path)
    except workstation.WorkstationError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "pc_terminal_search", {"kind": body.kind, "query": body.query[:120]})
    return res


@app.get("/pc/telemetry")
async def pc_telemetry_get(user: str = Depends(auth)):
    """Загрузка CPU/ОЗУ/диска/температуры, микрофон/камера и список аудиовыходов этого ПК."""
    if computer is None:
        return {"enabled": False}
    return {**await computer.telemetry(), "call": call_watch.public()}


@app.post("/pc/audio-output")
async def pc_audio_output_post(body: PcSinkIn, user: str = Depends(auth)):
    if computer is None:
        raise HTTPException(409, "управление компьютером выключено (JARVIS_PC_CONTROL)")
    try:
        msg = await computer.set_audio_sink(body.sink_id)
    except pc.PCError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "pc_audio_output", {"sink_id": body.sink_id})
    return {"ok": True, "text": msg}


@app.post("/pc/power")
async def pc_power_post(body: PcPowerIn, user: str = Depends(auth)):
    if computer is None:
        raise HTTPException(409, "управление компьютером выключено (JARVIS_PC_CONTROL)")
    store.log(user, "app", "tool", "pc_power", {"action": body.action})
    try:
        msg = await computer.power(body.action)
    except pc.PCError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "text": msg}


@app.get("/stats/spending")
async def stats_spending(days: int = 14, user: str = Depends(auth)):
    """Расходы по дням, моделям/контурам, каналам и доле попаданий в кэш."""
    return store.spending(min(max(days, 1), 90))


@app.get("/tasks/active")
async def tasks_active(user: str = Depends(auth)):
    """Что выполняется прямо сейчас: ход агента, активные сценарии и запуски Claude Code."""
    return {
        "agent_busy": brain.busy(user),
        "scenarios": sorted(scenarios._running),
        "code_runs": runner.active(),
    }


@app.post("/memory/digest")
async def memory_digest_post(user: str = Depends(auth)):
    """Сформировать и записать раздел `## Итоги дня` в сегодняшнюю заметку `40_Journal/YYYY-MM-DD.md`."""
    res = await asyncio.to_thread(daily_digest.build_and_save)
    store.log(user, "app", "tool", "memory_digest", {"file": res["file"], "turns": res["turns"]})
    return res


class VaultNoteIn(BaseModel):
    path: str
    content: str


_VAULT_SKIP = frozenset({".obsidian", ".trash", ".git", "99_System"})


def _vault_file(rel: str) -> tuple[Path, str]:
    raw = (rel or "").strip().replace("\\", "/").lstrip("/")
    if not raw or ".." in Path(raw).parts or not raw.lower().endswith(".md"):
        raise HTTPException(400, "укажите относительный путь к .md-заметке внутри vault")
    if any(p in _VAULT_SKIP or p.startswith(".") for p in Path(raw).parts):
        raise HTTPException(403, "служебные папки vault недоступны для редактирования")
    root = settings.vault.resolve()
    target = (root / raw).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(403, "выход за пределы папки vault запрещён")
    return target, target.relative_to(root).as_posix()


def _list_vault_notes(folder: str = "", limit: int = 80) -> list[dict]:
    root = settings.vault.resolve()
    if not root.is_dir():
        return []
    want_folder = folder.strip().strip("/").lower()
    items: list[dict] = []
    for p in root.rglob("*.md"):
        rel = p.relative_to(root)
        if any(part in _VAULT_SKIP or part.startswith(".") for part in rel.parts):
            continue
        top = rel.parts[0] if len(rel.parts) > 1 else ""
        if want_folder and top.lower() != want_folder:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        items.append({
            "path": rel.as_posix(),
            "title": p.stem,
            "folder": top,
            "size": st.st_size,
            "mtime": round(st.st_mtime, 1),
        })
    items.sort(key=lambda x: -x["mtime"])
    return items[:limit]


@app.get("/vault/search")
async def vault_search_get(q: str = "", limit: int = 8, folder: str = "", user: str = Depends(auth)):
    """Ранжированный BM25-поиск по заметкам Obsidian-vault."""
    hits = await asyncio.to_thread(vault_search.search_vault, settings.vault, q, min(max(limit, 1), 30), folder)
    return [{"path": h.path, "title": h.title, "score": h.score, "snippet": h.snippet} for h in hits]


@app.get("/vault/notes")
async def vault_notes_get(folder: str = "", limit: int = 80, user: str = Depends(auth)):
    """Список заметок Obsidian-vault, отсортированный по дате изменения."""
    return await asyncio.to_thread(_list_vault_notes, folder, min(max(limit, 1), 200))


@app.get("/vault/note")
async def vault_note_get(path: str, user: str = Depends(auth)):
    """Прочитать одну .md-заметку из vault."""
    target, rel = _vault_file(path)
    if not target.is_file():
        raise HTTPException(404, f"заметка не найдена: {rel}")
    try:
        content = await asyncio.to_thread(target.read_text, "utf-8")
        mtime = round(target.stat().st_mtime, 1)
    except OSError as e:
        raise HTTPException(500, f"не удалось прочитать заметку: {e}") from e
    return {"path": rel, "title": target.stem, "content": content, "mtime": mtime}


@app.put("/vault/note")
async def vault_note_put(body: VaultNoteIn, user: str = Depends(auth)):
    """Создать или сохранить .md-заметку в vault."""
    if len(body.content.encode("utf-8")) > 512_000:
        raise HTTPException(413, "заметка слишком большая (предел 500 КБ)")
    target, rel = _vault_file(body.path)

    def write_sync() -> float:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body.content, encoding="utf-8")
        return round(target.stat().st_mtime, 1)

    mtime = await asyncio.to_thread(write_sync)
    store.log(user, "app", "tool", "vault_note_save", {"path": rel, "chars": len(body.content)})
    return {"ok": True, "path": rel, "title": target.stem, "mtime": mtime}


@app.get("/confirmations")
async def confirmations(user: str = Depends(auth)):
    return confirms.pending()


@app.post("/confirmations/{confirm_id}")
async def confirmation_resolve(confirm_id: str, body: ConfirmIn, user: str = Depends(auth)):
    if not confirms.resolve(confirm_id, body.approve, by="app"):
        raise HTTPException(404, "подтверждение не найдено или уже закрыто")
    return {"ok": True}


@app.get("/schedule")
async def schedule_list(who: dict = Depends(household)):
    """Активные таймеры, напоминания и будильники; звенящие — первыми."""
    return [scheduler.public(i) for i in scheduler.active()]


@app.post("/schedule/{item_id}/stop")
async def schedule_stop(item_id: int, who: dict = Depends(household)):
    if not await scheduler.stop(item_id, by="app"):
        raise HTTPException(404, "запись не звенит")
    return {"ok": True}


@app.post("/schedule/{item_id}/snooze")
async def schedule_snooze(item_id: int, body: SnoozeIn, who: dict = Depends(household)):
    if not 1 <= body.minutes <= 720 or not await scheduler.snooze(item_id, body.minutes, by="app"):
        raise HTTPException(404, "запись нельзя отложить")
    return {"ok": True}


@app.delete("/schedule/{item_id}")
async def schedule_cancel(item_id: int, user: str = Depends(auth)):
    try:
        await scheduler.call("schedule_cancel", {"id": item_id}, "app")
    except ScheduleError as e:
        raise HTTPException(404, str(e)) from e
    return {"ok": True}


@app.get("/scenarios")
async def scenario_list(who: dict = Depends(household)):
    return [scenarios.public(s) for s in scenarios.load()]


def _scenario(name: str):
    scene = next((s for s in scenarios.load() if s.id == name), None)
    if scene is None:
        raise HTTPException(404, "нет такого сценария")
    return scene


@app.post("/scenarios")
async def scenario_create(body: ScenarioIn, user: str = Depends(auth)):
    """Своя голосовая команда из приложения: фразы и шаги. Владелец собрал её сам — подтверждение не нужно."""
    try:
        text = await scenarios.save(body.model_dump(), channel="app", by_owner=True)
    except ScenarioError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "scenario_save", {"name": body.name, "phrases": body.phrases})
    return {"ok": True, "text": text}


@app.post("/scenarios/{name}/phrases")
async def scenario_phrases(name: str, body: PhrasesIn, user: str = Depends(auth)):
    _scenario(name)
    try:
        return scenarios.public(scenarios.set_phrases(name, body.phrases, body.without_name))
    except (ScenarioError, OSError) as e:
        raise HTTPException(400, str(e)) from e


@app.post("/scenarios/{name}/run")
async def scenario_run(name: str, who: dict = Depends(household)):
    """Запуск кнопкой. Возвращает то, что сценарий сказал; сбой шага — в тексте, а не в коде ответа."""
    scene = _scenario(name)
    if who["role"] != "owner":
        if blocked := owner_only(scene):  # иначе шаги шли бы от имени владельца
            raise HTTPException(403, "Этот сценарий запускает только владелец: " + "; ".join(blocked))
        store.log(who["key"], "app", "tool", "scenario_run", {"name": name, "by": who["name"]})
    text = "".join([p async for p in scenarios.respond("owner", scene, "app")]).strip()  # сценарии — владельца
    return {"ok": True, "text": text}


@app.post("/scenarios/{name}/enabled")
async def scenario_enabled(name: str, body: EnabledIn, user: str = Depends(auth)):
    _scenario(name)
    try:
        return scenarios.public(scenarios.set_enabled(name, body.enabled))
    except (ScenarioError, OSError) as e:
        raise HTTPException(409, str(e)) from e


@app.delete("/scenarios/{name}")
async def scenario_delete(name: str, user: str = Depends(auth)):
    _scenario(name)
    try:
        scenarios.delete(name)
    except (ScenarioError, OSError) as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "scenario_delete", {"name": name})
    return {"ok": True}


async def _panel(call):
    try:
        return await call
    except PanelError as e:
        raise HTTPException(502 if "недоступен" in str(e) or "ответил" in str(e) else 400, str(e)) from e


@app.get("/me")
async def me(who: dict = Depends(auth_any)):
    """Кто подключился: приложение по роли решает, какой интерфейс показать."""
    # адрес ядра в домашней сети: дома приложение ходит напрямую, а не через ретранслятор Tailscale
    return {"role": who["role"], "user": who["name"], "name": settings.assistant_name, "lan": lan_mod.lan_url()}


@app.get("/home")
async def home_overview(who: dict = Depends(auth_any)):
    """Вкладка «Дом»: устройства по комнатам, службы производителей, найденное в сети.

    Жильцу — весь дом без учётных записей служб и мастера добавления; простому профилю — только то,
    что открыто ассистенту.
    """
    overview = await _panel(panel.overview())
    return {"owner": overview, "resident": resident_view(overview)}.get(who["role"]) or simple_view(overview)


class WebhookIn(BaseModel):
    event: str = "home"
    message: str = ""
    scenario: str = ""
    announce: bool = True
    notify: bool = True
    priority: int = 4  # 5 — тревога (протечка, дым): озвучивается даже в тихие часы


@app.post("/home/entity/{entity_id}")
async def home_act(entity_id: str, body: HomeActIn, who: dict = Depends(auth_any)):
    if who["role"] == "simple" or settings.confirm_entities:
        if not panel._index and panel.enabled:
            await _panel(panel.overview())
    if who["role"] == "simple" and not panel.allowed(entity_id):
        raise HTTPException(403, "этому профилю это устройство недоступно")
    store.log(who["key"], "app", "tool", "home_panel",
              {"entity_id": entity_id, "action": body.action, "value": body.value, "by": who["name"]})
    try:
        service_call(entity_id, body.action, body.value)
    except PanelError as e:
        raise HTTPException(400, str(e)) from e
    if settings.confirm_entities:
        known = panel._index.get(entity_id)
        friendly = (known[0].get("name") or known[0].get("original_name") or entity_id) if known else entity_id
        if home_needs_confirm(body.action, (entity_id, friendly), settings.confirm_entities):
            approved = await confirms.ask(
                f"Подтвердить: {friendly} → {body.action}?",
                f"Устройство: {entity_id} (запросил: {who['name']})",
                timeout=120.0,
                channel="home",
            )
            if not approved:
                raise HTTPException(403, "действие не подтверждено владельцем")
    return await _panel(panel.act(entity_id, body.action, body.value))


@app.post("/home/webhook")
async def home_webhook(
    body: WebhookIn,
    authorization: str = Header(default=""),
    x_jarvis_token: str = Header(default=""),
):
    """Входящий вебхук из автоматизаций Home Assistant (датчики протечки, дыма, двери, стирки)."""
    wh_tok = settings.webhook_token
    by_header = bool(wh_tok and x_jarvis_token and hmac.compare_digest(x_jarvis_token.encode(), wh_tok.encode()))
    by_bearer_wh = bool(wh_tok and _same(authorization, wh_tok))
    by_owner = _same(authorization, settings.api_token)
    if not (by_header or by_bearer_wh or by_owner):
        raise HTTPException(401, "неверный токен вебхука")
    event = (body.event or "home").strip()[:80]
    msg = body.message.strip()[:500]
    prio = min(max(body.priority, 1), 5)
    urgent = prio >= 5
    store.log("webhook", "home", "alert", f"webhook:{event}",
              {"event": event, "message": msg, "scenario": body.scenario, "priority": prio})
    announced = False
    if msg:
        if urgent:
            bus.publish({"type": "health", "text": f"⚠️ {msg}"})
        if body.notify and notifier.available:
            with contextlib.suppress(Exception):
                await notifier.send(msg, title="Умный дом", priority=prio, private=not urgent)
        if body.announce:
            with contextlib.suppress(Exception):
                announced = await voice.announce(msg, urgent=urgent)
    scenario_text = ""
    if body.scenario.strip():
        sc = scenarios.get(body.scenario.strip())
        if sc is None:
            raise HTTPException(404, f"сценарий не найден: {body.scenario.strip()}")
        scenario_text = "".join([p async for p in scenarios.respond("owner", sc, "webhook")]).strip()
    return {"ok": True, "announced": announced, "scenario_text": scenario_text}


class SceneCaptureIn(BaseModel):
    name: str
    area: str = ""
    phrases: list[str] = []


@app.get("/home/report")
async def home_report_get(who: dict = Depends(household)):
    """Сводка по дому: климат по комнатам, включённые приборы, ватты и оффлайн-устройства."""
    return await _panel(panel.report())


@app.post("/home/broadcast")
async def home_broadcast_post(body: SayIn, who: dict = Depends(household)):
    """Объявить фразу на всех говорящих колонках дома и голосовых клиентах."""
    res = await _panel(panel.broadcast_say(body.text))
    with contextlib.suppress(Exception):
        await voice.announce(body.text.strip()[:300], urgent=True)
    store.log(who["key"], "app", "tool", "home_broadcast", {"text": body.text[:300], "by": who["name"]})
    return res


@app.post("/home/undo")
async def home_undo_post(who: dict = Depends(household)):
    """Вернуть прежнее состояние последнего переключённого устройства."""
    res = await _panel(panel.undo())
    store.log(who["key"], "app", "tool", "home_undo", {**res, "by": who["name"]})
    return res


@app.post("/home/scenes/capture")
async def home_scene_capture(body: SceneCaptureIn, user: str = Depends(auth)):
    """Сохранить текущее состояние комнаты (или дома) как голосовой сценарий."""
    steps = await _panel(panel.scene_steps(body.area))
    clean_name = body.name.strip()
    phrases = [p.strip() for p in body.phrases if p.strip()] or [f"сцена {clean_name.lower()}"]
    try:
        text = await scenarios.save(
            {"name": clean_name, "phrases": phrases, "steps": steps},
            channel="app",
            by_owner=True,
        )
    except ScenarioError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "scenario_save", {"name": clean_name, "phrases": phrases, "area": body.area})
    return {"ok": True, "text": text, "steps_count": len(steps)}


@app.post("/home/entity/{entity_id}/say")
async def home_say(entity_id: str, body: SayIn, who: dict = Depends(household)):
    """Произнести текст на колонке (Яндекс Станция)."""
    store.log(who["key"], "app", "tool", "home_say", {"entity_id": entity_id, "text": body.text[:300], "by": who["name"]})
    return await _panel(panel.say(entity_id, body.text))


@app.post("/home/entity/{entity_id}/remote")
async def home_remote(entity_id: str, body: RemoteKeyIn, who: dict = Depends(household)):
    """Кнопка пульта телевизора Android TV."""
    store.log(who["key"], "app", "tool", "home_remote",
              {"entity_id": entity_id, "command": body.command, "repeats": body.repeats, "by": who["name"]})
    return await _panel(panel.remote_key(entity_id, body.command, body.repeats))


@app.post("/home/entity/{entity_id}/app")
async def home_app(entity_id: str, body: RemoteAppIn, who: dict = Depends(household)):
    """Запустить приложение или видео YouTube на телевизоре Android TV."""
    store.log(who["key"], "app", "tool", "home_tv_app",
              {"entity_id": entity_id, "app": body.app[:200], "by": who["name"]})
    if television is not None and television.adb is not None and tv.resolve_app(body.app):
        try:   # через ADB — приложением, а не ссылкой в браузере (Android TV Remote на Xiaomi пакет не открывает)
            title, activity = await television.launch_app(body.app, entity_id)
        except tv.TVError as e:
            raise HTTPException(502 if "ADB" in str(e) or "связи" in str(e) else 400, str(e)) from e
        return {"ok": True, "title": title, "activity": activity}
    return await _panel(panel.remote_app(entity_id, body.app))


# --- настройки из приложения -----------------------------------------------------------------------

@app.post("/client-log")
async def client_log_write(request: Request, authorization: str = Header(default="")):
    """Ошибка из приложения → data/logs/client.jsonl. Без токена тоже принимается (сбой входа важен), но с пределом."""
    source = request.client.host if request.client else "?"
    if not client_log.allowed(source):
        raise HTTPException(429, "слишком много записей — подождите минуту")
    raw = await request.body()
    if len(raw) > 16_000:
        raise HTTPException(413, "запись слишком большая")
    try:
        entry = json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(400, "нужен JSON") from None
    if not isinstance(entry, dict):
        raise HTTPException(400, "нужен JSON-объект")
    who = who_of(authorization)
    client_log.write(entry, source, who["key"] if who else "anonymous")
    return {"ok": True}


@app.get("/client-log")
async def client_log_read(limit: int = 100, user: str = Depends(auth)):
    """Последние ошибки приложения — для разбора."""
    return client_log.recent(min(max(limit, 1), 500))


@app.get("/settings")
async def settings_get(user: str = Depends(auth)):
    """Все настройки, которые можно менять из приложения: значение, источник (.env, приложение, по умолчанию).

    Значений ключей и токенов здесь нет — только «задан» или «не задан».
    """
    return overrides.describe()


@app.put("/settings")
async def settings_put(body: SettingsIn, user: str = Depends(auth)):
    try:
        changed = overrides.save(body.changes)
    except overrides.SettingsError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "settings_save", {"changed": changed})  # какие — да, значения — нет
    if "JARVIS_WAKE_WORDS" in changed:  # имя и слова активации — сразу: голос, агент, Telegram, сводка
        settings.rename(overrides.take_live("JARVIS_WAKE_WORDS"))
        voice.set_wake(WakeWords(settings.wake_list))
    if "JARVIS_TTS_VOICE" in changed:
        new_voice = overrides.take_live("JARVIS_TTS_VOICE")
        object.__setattr__(settings, "tts_voice", new_voice)
        if hasattr(speech, "set_voice"):
            speech.set_voice(new_voice)
    if "JARVIS_QUIET_HOURS" in changed:
        new_quiet = overrides.take_live("JARVIS_QUIET_HOURS")
        object.__setattr__(settings, "quiet_hours", new_quiet)
        voice.quiet_hours = new_quiet
    if "JARVIS_CONFIRM_ENTITIES" in changed:
        raw_entities = overrides.take_live("JARVIS_CONFIRM_ENTITIES")
        items = tuple(x.strip() for x in raw_entities.replace("\n", ";").split(";") if x.strip())
        object.__setattr__(settings, "confirm_entities", items)
    if "JARVIS_WEBHOOK_TOKEN" in changed:
        object.__setattr__(settings, "webhook_token", overrides.take_live("JARVIS_WEBHOOK_TOKEN").strip())
    if "JARVIS_MODE" in changed:
        new_mode = overrides.take_live("JARVIS_MODE") or "normal"
        object.__setattr__(settings, "mode", new_mode)
        voice.mode = new_mode
        bus.publish({"type": "mode", "mode": new_mode})
    if "JARVIS_AGENT_SOFT_USD" in changed:
        raw_soft = overrides.take_live("JARVIS_AGENT_SOFT_USD")
        object.__setattr__(settings, "agent_soft_usd", float(raw_soft or 0))
    if "JARVIS_DOOR_ALERT_MIN" in changed:
        raw_door = overrides.take_live("JARVIS_DOOR_ALERT_MIN")
        object.__setattr__(settings, "door_alert_min", float(raw_door or 0))
    if "JARVIS_EXTRA_MCP" in changed:
        raw_mcp = overrides.take_live("JARVIS_EXTRA_MCP")
        items_mcp = tuple(x.strip() for x in raw_mcp.replace("\n", ";").split(";") if x.strip())
        object.__setattr__(settings, "extra_mcp", items_mcp)
    if "JARVIS_DAILY_DIGEST_AT" in changed:
        object.__setattr__(settings, "daily_digest_at", overrides.take_live("JARVIS_DAILY_DIGEST_AT").strip())
    for key, attr in (("JARVIS_CALL_PAUSE", "call_pause"), ("JARVIS_HASS_PC_SENSORS", "hass_pc_sensors")):
        if key in changed:
            object.__setattr__(settings, attr, overrides.take_live(key).strip().lower() in ("1", "true", "yes", "on"))
    if "JARVIS_CALL_APPS" in changed:
        object.__setattr__(settings, "call_apps", overrides.take_live("JARVIS_CALL_APPS").strip())
    if "JARVIS_LOCAL_LLM_URL" in changed:
        object.__setattr__(settings, "local_llm_url", overrides.take_live("JARVIS_LOCAL_LLM_URL").strip().rstrip("/"))
    if "JARVIS_LOCAL_LLM_MODEL" in changed:
        object.__setattr__(settings, "local_llm_model", overrides.take_live("JARVIS_LOCAL_LLM_MODEL").strip() or "qwen2.5:7b")
    # телевизор: адрес ADB и плейлист каналов — сразу, без перезапуска
    if "JARVIS_TV_ADB" in changed:
        object.__setattr__(settings, "tv_adb", overrides.take_live("JARVIS_TV_ADB").strip())
        if television is not None:
            television.adb = tv.Adb(settings.tv_adb) if settings.tv_adb else None
    if "JARVIS_TV_PLAYLIST" in changed:
        object.__setattr__(settings, "tv_playlist", overrides.take_live("JARVIS_TV_PLAYLIST").strip())
        if television is not None:
            television.playlist = tv.Playlist(settings.tv_playlist) if settings.tv_playlist else None
    return {**overrides.describe(), "changed": changed}


@app.post("/settings/restart")
async def settings_restart(user: str = Depends(auth)):
    """Перезапустить ядро, чтобы сохранённые настройки вступили в силу. Работает, когда ядро — служба systemd."""
    if not os.getenv("INVOCATION_ID"):
        raise HTTPException(409, "ядро запущено не службой systemd — перезапустите его вручную")
    if not shutil.which("systemctl"):
        raise HTTPException(409, "нет systemctl — перезапустите ядро вручную")
    unit = os.getenv("JARVIS_UNIT", "jarvis-core.service")
    store.log(user, "app", "tool", "core_restart", {})

    async def later():
        # Ответ должен уйти раньше, чем ядро начнёт останавливаться: systemctl живёт в той же группе процессов,
        # и systemd завершает его вместе с ядром — дождаться его кода выхода всё равно не получится.
        await asyncio.sleep(0.5)
        try:
            await asyncio.create_subprocess_exec("systemctl", "--user", "--no-block", "restart", unit)
        except OSError:
            log.exception("перезапуск ядра не удался")

    _restarts.add(job := asyncio.create_task(later()))
    job.add_done_callback(_restarts.discard)
    return {"ok": True}


_restarts: set[asyncio.Task] = set()


# --- доступ для остальных -------------------------------------------------------------------------

@app.get("/access")
async def access_list(user: str = Depends(auth)):
    """Кому выдан доступ и какие приглашения ждут."""
    return {"users": access.users(), "pending": access.pending(), "roles": ROLES,
            "simple_token": bool(settings.simple_token)}


@app.post("/access/invite")
async def access_invite(body: InviteIn, user: str = Depends(auth)):
    """Одноразовый код на десять минут: человек вводит его в приложении и получает свой доступ."""
    try:
        made = access.invite(body.name, body.role)
    except AccessError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "access_invite", {"name": made["name"], "role": made["role"]})
    return made


@app.post("/access/invites/cancel")
async def access_cancel(user: str = Depends(auth)):
    return {"ok": True, "cancelled": access.cancel_invites()}


@app.delete("/access/{user_id}")
async def access_revoke(user_id: int, user: str = Depends(auth)):
    """Забрать доступ: токен перестаёт работать сразу, открытые ленты событий закрываются."""
    gone = next((u for u in access.users() if u["id"] == user_id), None)
    if gone is None or not access.revoke(user_id):
        raise HTTPException(404, "нет такого доступа")
    for ws in list(live.pop(user_id, ())):
        with contextlib.suppress(Exception):
            await ws.close(code=4401)
    store.log(user, "app", "tool", "access_revoke", {"name": gone["name"], "role": gone["role"]})
    return {"ok": True}


_redeem_lock = asyncio.Lock()


@app.post("/access/redeem")
async def access_redeem(body: RedeemIn):
    """Вход по коду от владельца — без токена. Неверные коды считаются; пять подряд закрывают вход на минуту."""
    if not settings.api_token:
        raise HTTPException(503, "JARVIS_API_TOKEN не задан — HTTP API выключен")
    async with _redeem_lock:  # подбор кода параллельными запросами не обходит счётчик
        try:
            made = access.redeem(body.code)
        except AccessError as e:
            raise HTTPException(403, str(e)) from e
    store.log(f"{made['role']}:{made['id']}", "app", "tool", "access_redeem", {"name": made["name"], "role": made["role"]})
    return made


class PairStartIn(BaseModel):
    name: str = ""


class PairPollIn(BaseModel):
    secret: str


class PairApproveIn(BaseModel):
    code: str
    name: str = ""
    role: str = "owner"


@app.post("/access/pair/start")
async def access_pair_start(body: PairStartIn):
    """Телевизор без камеры и клавиатуры: показывает QR, владелец сканирует его телефоном и подтверждает."""
    if not settings.api_token:
        raise HTTPException(503, "JARVIS_API_TOKEN не задан — HTTP API выключен")
    try:
        return access.pair_start(body.name)
    except AccessError as e:
        raise HTTPException(429, str(e)) from e


@app.post("/access/pair/poll")
async def access_pair_poll(body: PairPollIn):
    made = access.pair_poll(body.secret)
    if made["state"] == "approved":
        store.log(f"{made['role']}:{made['id']}", "app", "tool", "access_pair", {"name": made["name"], "role": made["role"]})
    return made


@app.get("/access/pair/{code}")
async def access_pair_info(code: str, user: str = Depends(auth)):
    try:
        return access.pair_info(code)
    except AccessError as e:
        raise HTTPException(404, str(e)) from e


@app.post("/access/pair/approve")
async def access_pair_approve(body: PairApproveIn, user: str = Depends(auth)):
    try:
        made = access.pair_approve(body.code, body.name, body.role)
    except AccessError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "access_pair_approve", {"name": made["name"], "role": made["role"]})
    return {"ok": True, **made}


_help_at = 0.0


@app.post("/help")
async def call_for_help(who: dict = Depends(auth_any)):
    """Кнопка «Позвать» в простом профиле: владелец получает уведомление и слышит фразу. Не чаще раза в 30 секунд."""
    global _help_at
    now = asyncio.get_running_loop().time()
    if now - _help_at < 30:
        return {"ok": True, "repeated": True}
    _help_at = now
    text = "🆘 Вас зовут: в приложении нажали «Позвать»" + (f" ({who['name']})." if who["id"] > 0 else ".")
    store.log(who["key"], "app", "alert", "help", text)
    bus.publish({"type": "health", "text": text})
    if notifier.available:
        await notifier.send(text, title="Jarvis", priority=5, private=False)
    with contextlib.suppress(Exception):
        await voice.announce("Вас зовут.", urgent=True)
    return {"ok": True, "repeated": False}


@app.post("/home/entity/{entity_id}/expose")
async def home_expose(entity_id: str, body: ExposeIn, user: str = Depends(auth)):
    store.log(user, "app", "tool", "home_expose", {"entity_id": entity_id, "exposed": body.exposed})
    return await _panel(panel.expose(entity_id, body.exposed))


@app.post("/home/entity/{entity_id}/settings")
async def home_settings(entity_id: str, body: DeviceIn, user: str = Depends(auth)):
    """Название, комната и имена для голоса: правится запись устройства в Home Assistant."""
    store.log(user, "app", "tool", "home_settings", {"entity_id": entity_id, **body.model_dump(exclude_none=True)})
    return await _panel(panel.update(entity_id, body.name, body.area_id, body.new_area, body.aliases))


@app.post("/home/integrations/{entry_id}/reload")
async def home_reload(entry_id: str, user: str = Depends(auth)):
    return await _panel(panel.reload(entry_id))


@app.get("/home/flows/{flow_id}")
async def home_flow(flow_id: str, user: str = Depends(auth)):
    return await _panel(panel.flow(flow_id))


@app.post("/home/flows/{flow_id}")
async def home_flow_answer(flow_id: str, body: FlowIn, user: str = Depends(auth)):
    store.log(user, "app", "tool", "home_add_device", {"flow_id": flow_id, "fields": sorted(body.data)})
    return await _panel(panel.flow(flow_id, body.data))


# --- Claude Code в проектах (coderun.py); всё — только владельцу --------------------------------------

class ProjectIn(BaseModel):
    path: str
    id: str | None = None
    sensitive: bool = False


class PinIn(BaseModel):
    test_cmd: str | None = None
    build_cmd: str | None = None
    python: str | None = None
    deps_links: list[str] | None = None
    ship: str | None = None
    allow_tracked_secrets: bool | None = None
    expected_hash: str


class RunIn(BaseModel):
    task: str
    budget_usd: float | None = None


class ProposeIn(BaseModel):
    mode: str | None = None
    subject: str | None = None


async def _code(call):
    """Отказ запуска (CodeError) — тем же кодом HTTP и текстом."""
    try:
        return await call if asyncio.iscoroutine(call) else call
    except CodeError as e:
        raise HTTPException(e.status, e.message) from e


def _call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except CodeError as e:
        raise HTTPException(e.status, e.message) from e


@app.get("/code/status")
async def code_status(user: str = Depends(auth)):
    return runner.status()


@app.post("/code/probe", status_code=202)
async def code_probe(user: str = Depends(auth)):
    """Проба песочницы (около $0.05–0.2). Итог — событием code_probe и в GET /code/status."""
    _call(runner.start_probe)
    store.log(user, "app", "tool", "code_probe_start", {})
    return {"ok": True}


@app.get("/projects/candidates")
async def project_candidates(user: str = Depends(auth)):
    return await _code(runner.candidates())


@app.post("/projects", status_code=201)
async def project_add(body: ProjectIn, user: str = Depends(auth)):
    return await _code(runner.add_project(body.path, body.id, body.sensitive))


@app.patch("/projects/{project_id}/code")
async def project_pin(project_id: str, body: PinIn, user: str = Depends(auth)):
    changes = body.model_dump(exclude_unset=True)
    expected = changes.pop("expected_hash")
    return _call(runner.patch_project, project_id, changes, expected)


@app.post("/projects/{project_id}/check-tests", status_code=202)
async def project_check_tests(project_id: str, user: str = Depends(auth)):
    _call(runner.check_tests, project_id)
    return {"ok": True}


@app.get("/projects/{project_id}/runs")
async def project_runs(project_id: str, limit: int = 20, user: str = Depends(auth)):
    return [r.public() for r in runner.list(project_id, max(1, min(limit, 100)))]


@app.post("/projects/{project_id}/runs", status_code=202)
async def project_run_start(project_id: str, body: RunIn, user: str = Depends(auth)):
    run = await _code(runner.start(project_id, body.task, body.budget_usd))
    return run.public()


@app.get("/runs")
async def runs_list(active: int = 0, limit: int = 30, user: str = Depends(auth)):
    if active:
        return runner.active()
    return [r.public() for r in runner.list(None, max(1, min(limit, 100)))]


def _run(run_id: str):
    run = runner.get(run_id)
    if run is None:
        raise HTTPException(404, "нет такого запуска")
    return run


@app.get("/runs/{run_id}")
async def run_get(run_id: str, after: int = 0, user: str = Depends(auth)):
    return {"run": _run(run_id).public(), "steps": runner.steps(run_id, after)}


@app.get("/runs/{run_id}/diff", response_class=PlainTextResponse)
async def run_diff(run_id: str, file: str = "", stat: int = 0, user: str = Depends(auth)):
    return PlainTextResponse(await _code(runner.diff(run_id, file or None, bool(stat))))


@app.post("/runs/{run_id}/cancel")
async def run_cancel(run_id: str, user: str = Depends(auth)):
    return (await _code(runner.cancel(run_id))).public()


@app.post("/runs/{run_id}/continue", status_code=202)
async def run_continue(run_id: str, body: RunIn, user: str = Depends(auth)):
    return (await _code(runner.follow_up(run_id, body.task, body.budget_usd))).public()


@app.post("/runs/{run_id}/propose", status_code=202)
async def run_propose(run_id: str, body: ProposeIn, user: str = Depends(auth)):
    run = await _code(runner.propose(run_id, body.mode, body.subject))
    return {"confirm_id": run.confirm_id, "run": run.public()}


@app.post("/runs/{run_id}/discard")
async def run_discard(run_id: str, user: str = Depends(auth)):
    return (await _code(runner.discard(run_id))).public()


@app.websocket("/events/ws")
async def events_ws(ws: WebSocket):
    """Живая лента: реплики из всех каналов, вызовы инструментов, запросы подтверждения.

    Жильцу — изменения в доме и звонки будильников; простому профилю — только изменения открытых ему
    устройств. Разговоров, журнала и подтверждений не видит никто, кроме владельца.
    """
    who = await ws_auth(ws, ("owner", "resident", "simple"))
    if who is None:
        return
    role = who["role"]
    if who["id"] > 0:
        live.setdefault(who["id"], set()).add(ws)
    q = bus.subscribe()
    try:
        hello = ({"type": "hello", "pending": confirms.pending(), "runs": runner.active()} if role == "owner"
                 else {"type": "hello", "pending": []})
        if role == "owner" and (shown := camvoice.recent_show()):
            hello["show"] = shown           # «покажи камеру» пришла, пока приложение ещё подключалось
        await ws.send_text(json.dumps(hello, ensure_ascii=False))

        def visible(event: dict) -> bool:
            # Владельцу — всё. Остальным — только дом и звонки: запуски кода (code_run, code_step, code_probe,
            # code_check), журнал и подтверждения до них не доходят.
            kind = event.get("type")
            if role == "owner":
                return True
            if role == "resident":
                return kind == "home" or kind == "alert"
            if kind != "home":
                return False
            item = event.get("item")
            return bool(event.get("reload")) or bool(item and item.get("exposed") and item.get("control"))

        async def pump():
            while True:
                event = await q.get()
                if visible(event):
                    await ws.send_text(json.dumps(event, ensure_ascii=False))

        async def drain():  # входящие игнорируем, ждём только закрытия
            while (await ws.receive())["type"] != "websocket.disconnect":
                pass

        tasks = [asyncio.create_task(pump()), asyncio.create_task(drain())]
        done, rest = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in rest:
            t.cancel()
            with contextlib.suppress(BaseException):
                await t
        for t in done:  # клиент ушёл — это не ошибка; иначе asyncio пишет «exception was never retrieved»
            if not t.cancelled() and t.exception() is not None and not isinstance(t.exception(), (WebSocketDisconnect, OSError)):
                log.warning("лента событий: %r", t.exception())
    finally:
        bus.unsubscribe(q)
        live.get(who["id"], set()).discard(ws)


# --- камеры: смотреть вебкамеру ПК и камеры телефона/планшета (только владелец) ----------------------
class CameraPcIn(BaseModel):
    allow: bool


class CameraTicketIn(BaseModel):
    source: str


@app.get("/cameras")
async def cameras_list(user: str = Depends(auth)):
    return cams.listing()


@app.post("/cameras/pc")
async def cameras_pc(body: CameraPcIn, user: str = Depends(auth)):
    """Разрешить или запретить смотреть вебкамеру этого ПК; выключение сразу обрывает просмотр."""
    cams.allow_pc(body.allow)
    store.log(user, "app", "tool", "camera_pc", {"allow": body.allow})
    return cams.listing()


class IpCameraIn(BaseModel):
    id: str = ""
    name: str = ""
    host: str = ""
    port: int = 554
    path: str = "/11"
    user: str = ""
    password: str = ""        # пусто при правке — оставить прежний


@app.post("/cameras/ip/test")
async def cameras_ip_test(body: IpCameraIn, user: str = Depends(auth)):
    """Проверить камеру до сохранения: один кадр превью или понятная причина, почему нет."""
    try:
        frame = await cameras_mod.probe(cams.test_url(body.model_dump()))
    except cameras_mod.CameraError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "preview": "data:image/jpeg;base64," + base64.b64encode(frame).decode()}


@app.post("/cameras/ip")
async def cameras_ip_save(body: IpCameraIn, user: str = Depends(auth)):
    """Добавить или поправить IP-камеру; действует сразу. Пароль хранится в ядре и наружу не отдаётся."""
    try:
        cam = cams.save_ip(body.model_dump())
    except cameras_mod.CameraError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "camera_ip_save", {"name": cam.name, "host": cam.host})
    recorder.configure(record_plan())
    bus.publish({"type": "camera", "source": cam.id, "name": cam.name, "watching": []})
    return cams.listing()


@app.delete("/cameras/ip/{cam_id}")
async def cameras_ip_remove(cam_id: str, user: str = Depends(auth)):
    if not cams.remove_ip(cam_id):
        raise HTTPException(404, "нет такой камеры")
    store.log(user, "app", "tool", "camera_ip_remove", {"id": cam_id})
    recorder.configure(record_plan())
    bus.publish({"type": "camera", "source": cam_id, "name": "", "watching": []})
    return cams.listing()


# --- записи камер и управление камерой ----------------------------------------------------------------
MEDIA_TTL = 900.0
media_tokens: dict[str, float] = {}


def media_ok(t: str) -> bool:
    now = time.monotonic()
    for k in [k for k, v in media_tokens.items() if v < now]:
        del media_tokens[k]
    return bool(t) and t in media_tokens


@app.post("/recordings/token")
async def recordings_token(user: str = Depends(auth)):
    """Ключ на 15 минут для <video>/<img> записей: заголовок Authorization они не умеют, а токен в адресе — в журнал."""
    t = secrets.token_urlsafe(18)
    media_tokens[t] = time.monotonic() + MEDIA_TTL
    return {"token": t, "ttl": MEDIA_TTL}


@app.get("/recordings")
async def recordings_list(camera: str = "", day: str = "", user: str = Depends(auth)):
    """Записи и события за сутки (day — ГГГГ-ММ-ДД, пусто — сегодня)."""
    try:
        since, until = recorder_mod.day_bounds(day or time.strftime("%Y-%m-%d"))
    except ValueError as e:
        raise HTTPException(400, "день — ГГГГ-ММ-ДД") from e
    cams_list = recorder.status()
    cid = camera or (cams_list[0]["id"] if cams_list else "")
    return {"cameras": cams_list, "camera": cid, "segments": recorder.segments(cid, since, until),
            "events": [e.public() for e in recorder.events(cid, since, until)], "summary": camera_summary.last}


@app.get("/recordings/media/{camera}/{name}")
async def recordings_media(camera: str, name: str, t: str = ""):
    if not media_ok(t):
        raise HTTPException(403, "ссылка на запись устарела — откройте записи заново")
    p = await recorder.playable(camera, name)     # обычный MP4 с оглавлением в начале — играет сразу
    if not p:
        raise HTTPException(404, "нет такой записи")
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "no-store"})


@app.get("/recordings/strangers")
async def recordings_strangers(days: float = 7, user: str = Depends(auth)):
    """Кадры незнакомых людей (хранятся отдельно от записей, не удаляются вместе с ними)."""
    return {"items": sentry.strangers(time.time() - days * 86400)[:200]}


@app.get("/recordings/stranger/{name}")
async def recordings_stranger(name: str, t: str = ""):
    if not media_ok(t):
        raise HTTPException(403, "ссылка устарела")
    p = sentry.stranger_file(name)
    if not p:
        raise HTTPException(404, "нет такого снимка")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


class RecSendIn(BaseModel):
    ids: list[str]


@app.post("/recordings/send")
async def recordings_send(body: RecSendIn, user: str = Depends(auth)):
    """Кадры событий — в Telegram владельцу."""
    photos = []
    for eid in body.ids[:10]:
        p = recorder.thumb(eid)
        if p:
            r, e = recorder.find_event(eid)
            photos.append((p.read_bytes(), f"{r.name} · {time.strftime('%d.%m %H:%M:%S', time.localtime(e.start))}"
                           + (f" · {', '.join(e.who or e.labels)}" if (e.who or e.labels) else "")))
    if not photos:
        raise HTTPException(404, "у этих событий нет кадров")
    if not notifier.telegram:
        raise HTTPException(400, "Telegram не подключён")
    return {"sent": await notifier.send_photos(photos)}


@app.get("/recordings/thumb/{event}")
async def recordings_thumb(event: str, t: str = ""):
    if not media_ok(t):
        raise HTTPException(403, "ссылка устарела")
    p = recorder.thumb(event)
    if not p:
        raise HTTPException(404, "у события нет кадра")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.post("/recordings/summary")
async def recordings_summary(user: str = Depends(auth)):
    """Сводка по камерам за сутки прямо сейчас (утром она приходит сама)."""
    return {"text": await camera_summary.build()}


class CameraControlIn(BaseModel):
    key: str
    value: str | int | bool | None = None


def camera_control_of(cam_id: str) -> hichip.HiChip:
    cam = cams.ip.get(cam_id)
    if not cam:
        raise HTTPException(404, "управлять можно камерами, добавленными в приложении")
    return hichip.HiChip(cam.host, cam.user, cam.password)


@app.get("/cameras/ip/{cam_id}/control")
async def camera_control_get(cam_id: str, user: str = Depends(auth)):
    try:
        return await camera_control_of(cam_id).state()
    except hichip.CameraControlError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/cameras/ip/{cam_id}/control")
async def camera_control_set(cam_id: str, body: CameraControlIn, user: str = Depends(auth)):
    if body.key.startswith(("move", "preset_goto")):
        recorder.mute(cam_id, 30 if body.key == "move_hold" else 8)   # поворот — не «движение» для детектора
    try:
        res = await camera_control_of(cam_id).set(body.key, body.value)
    except hichip.CameraControlError as e:
        raise HTTPException(400, str(e)) from e
    if body.key == "move" and body.value == "stop":
        recorder.mute(cam_id, 5)
    if body.key not in ("move", "move_hold"):           # каждый шаг кнопки в журнал не пишем
        store.log(user, "app", "tool", "camera_control", {"camera": cam_id, "key": body.key, "value": body.value})
    return res


class CameraDoIn(BaseModel):
    action: str
    camera: str = ""
    device: str = ""
    number: int | None = None


@app.post("/cameras/do")
async def cameras_do(body: CameraDoIn, user: str = Depends(auth)):
    """То же, что голосом: повернуть, снимок, микрофон, подсветка, показать на экране."""
    try:
        text = await camvoice.call(body.model_dump(), "app")
    except (cameras_mod.CameraError, hichip.CameraControlError) as e:
        raise HTTPException(400, str(e)) from e
    return {"text": text}


class CameraRecordIn(BaseModel):
    source: str
    on: bool


@app.post("/cameras/record")
async def cameras_record(body: CameraRecordIn, user: str = Depends(auth)):
    """Записывать вебкамеру ПК или камеру устройства (хранится сутки). На устройстве при этом видна плашка."""
    try:
        cams.set_record(body.source, body.on)
    except cameras_mod.CameraError as e:
        raise HTTPException(400, str(e)) from e
    replan_frames()
    store.log(user, "app", "tool", "camera_record", {"source": body.source, "on": body.on})
    return cams.listing()


# --- кого узнавать на камерах и когда звать -----------------------------------------------------------
class PersonIn(BaseModel):
    name: str
    kind: str = "person"
    notify: bool = True


class PersonPatch(BaseModel):
    name: str | None = None
    notify: bool | None = None


class PhotoIn(BaseModel):
    data: str          # data:image/jpeg;base64,…


@app.get("/people")
async def people_list(user: str = Depends(auth)):
    return {"people": people.listing(), "sentry": sentry.settings()}


@app.post("/people")
async def people_add(body: PersonIn, user: str = Depends(auth)):
    try:
        people.add(body.name, body.kind, body.notify)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    store.log(user, "app", "tool", "people_add", {"kind": body.kind})
    return {"people": people.listing()}


@app.patch("/people/{pid}")
async def people_patch(pid: str, body: PersonPatch, user: str = Depends(auth)):
    if pid not in people.items:
        raise HTTPException(404, "нет такого")
    people.update(pid, **{k: v for k, v in body.model_dump().items() if v is not None})
    return {"people": people.listing()}


@app.delete("/people/{pid}")
async def people_remove(pid: str, user: str = Depends(auth)):
    if not people.remove(pid):
        raise HTTPException(404, "нет такого")
    store.log(user, "app", "tool", "people_remove", {})
    return {"people": people.listing()}


@app.post("/people/{pid}/photo")
async def people_photo_add(pid: str, body: PhotoIn, user: str = Depends(auth)):
    if pid not in people.items:
        raise HTTPException(404, "нет такого")
    try:
        await asyncio.to_thread(people.add_photo, pid, people_mod.decode_image(body.data))
    except (ValueError, binascii.Error) as e:
        raise HTTPException(400, str(e)) from e
    return {"people": people.listing()}


@app.delete("/people/{pid}/photo/{name}")
async def people_photo_remove(pid: str, name: str, user: str = Depends(auth)):
    if pid not in people.items:
        raise HTTPException(404, "нет такого")
    people.remove_photo(pid, name)
    return {"people": people.listing()}


@app.get("/people/{pid}/photo/{name}")
async def people_photo(pid: str, name: str, t: str = ""):
    if not media_ok(t):
        raise HTTPException(403, "ссылка устарела")
    p = people.photo(pid, name)
    if not p:
        raise HTTPException(404, "нет такого фото")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


class SentryIn(BaseModel):
    notify_unknown: bool | None = None
    notify_animals: bool | None = None
    presence: dict[str, list[str]] | None = None


@app.post("/sentry")
async def sentry_set(body: SentryIn, user: str = Depends(auth)):
    return sentry.configure({k: v for k, v in body.model_dump().items() if v is not None})


@app.get("/sentry/sensors")
async def sentry_sensors(user: str = Depends(auth)):
    """Датчики присутствия и движения из Home Assistant — привязать к камерам."""
    if not (settings.hass_url and settings.hass_token):
        return {"sensors": []}
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(f"{settings.hass_url.rstrip('/')}/api/states",
                            headers={"Authorization": f"Bearer {settings.hass_token}"})
        states = r.json() if r.status_code == 200 else []
    except (httpx.HTTPError, ValueError):
        states = []
    out = [{"id": s["entity_id"], "name": s.get("attributes", {}).get("friendly_name") or s["entity_id"],
            "kind": s.get("attributes", {}).get("device_class"), "state": s.get("state")}
           for s in states if s.get("entity_id", "").startswith("binary_sensor.")
           and s.get("attributes", {}).get("device_class") in ("occupancy", "presence", "motion")]
    return {"sensors": out}


@app.get("/notify/poll")
async def notify_poll(since: int = -1, wait: float = 50, user: str = Depends(auth)):
    """Долгий опрос для системных уведомлений приложения на Android: новые после since или ждать до wait секунд."""
    items = await notifier.app.wait(since, max(0.0, min(wait, 55.0)))
    return {"items": items, "last": notifier.app.last}


@app.post("/notify/test")
async def notify_test(user: str = Depends(auth)):
    """Проверка системных уведомлений приложения: только в приложение, Telegram не трогаем."""
    return notifier.app.add("Jarvis", "Проверка: уведомления на этом устройстве работают 👍", 3, "info")


# --- музыка в приложении (играет компьютер) -------------------------------------------------------------
class MusicPlayIn(BaseModel):
    query: str = ""
    kind: str = ""            # track | album | artist | playlist — найденное в поиске
    id: str = ""
    uid: str = ""
    title: str = ""
    start: int = 0            # с какого трека списка начать


class MusicQueueIn(BaseModel):
    action: str               # jump | next | add | remove | shuffle | repeat
    index: int | None = None  # номер в очереди: jump, remove
    ref: str = ""             # трек: next (играть следующим), add (в конец)
    mode: str = ""            # repeat: off | all | one


class MusicControlIn(BaseModel):
    action: str
    seconds: float | None = None


class MusicVolumeIn(BaseModel):
    level: int | None = None
    muted: bool | None = None


class MusicLikeIn(BaseModel):
    ref: str
    on: bool = True


class WaveIn(BaseModel):
    diversity: str = "default"
    mood: str = "all"
    language: str = "any"


async def music_call(fn):
    try:
        return await fn()
    except music.MusicError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:                 # библиотека Яндекса неофициальная: сеть, токен, перемены у Яндекса
        log.warning("музыка в приложении: %r", e)
        raise HTTPException(502, f"Яндекс Музыка не ответила: {str(e)[:120] or type(e).__name__}") from e


@app.get("/music/state")
async def music_state(user: str = Depends(auth)):
    return library.state()


@app.post("/music/play")
async def music_play(body: MusicPlayIn, user: str = Depends(auth)):
    if body.kind:
        text = await music_call(lambda: library.play_item(body.kind, body.id, body.uid, body.title, body.start))
    else:
        text = await music_call(lambda: library.play_query(body.query, body.title))
    store.log(user, "app", "tool", "music_play", {"query": body.title or body.query or body.kind})
    return {"text": text, **library.state()}


@app.post("/music/control")
async def music_control(body: MusicControlIn, user: str = Depends(auth)):
    try:
        text = library.control(body.action, body.seconds)
    except music.MusicError as e:
        raise HTTPException(400, str(e)) from e
    return {"text": text, **library.state()}


@app.post("/music/volume")
async def music_volume(body: MusicVolumeIn, user: str = Depends(auth)):
    library.volume(body.level, body.muted)
    return library.state()


class MusicOutputIn(BaseModel):
    output: str = ""                 # прежнее: pc | tv | both
    outputs: list[str] | None = None  # где играть одновременно: pc, tv, station, dev:<id>


@app.post("/music/output")
async def music_output(body: MusicOutputIn, user: str = Depends(auth)):
    """Где играет музыка: pc — компьютер, tv — телевизор, both — оба."""
    try:
        if body.outputs is not None:
            tunes.player.set_outputs(body.outputs)
        else:
            tunes.player.set_output(body.output)
    except music.MusicError as e:
        raise HTTPException(400, str(e)) from e
    return library.state()


@app.get("/music/tv/{key}")
async def music_tv_stream(key: str, request: Request):
    """Поток трека для телевизора: ключ выдаёт проигрыватель, ссылка Яндекса наружу не уходит."""
    url = music_streams.link(key)
    if not url:
        raise HTTPException(404, "ссылка на трек устарела")
    headers = {"Range": request.headers["range"]} if "range" in request.headers else {}
    client = httpx.AsyncClient(timeout=httpx.Timeout(30, read=60), follow_redirects=True)
    upstream = await client.send(client.build_request("GET", url, headers=headers), stream=True)
    keep = {k: v for k, v in upstream.headers.items()
            if k.lower() in ("content-type", "content-length", "content-range", "accept-ranges")}

    async def body():
        try:
            async for chunk in upstream.aiter_bytes(65536):
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(body(), status_code=upstream.status_code, headers=keep,
                             media_type=keep.get("content-type", "audio/mpeg"))


@app.get("/music/playlists")
async def music_playlists(user: str = Depends(auth)):
    return await music_call(library.playlists)


@app.get("/music/home")
async def music_home(fresh: bool = False, user: str = Depends(auth)):
    return await music_call(lambda: library.home(fresh))


@app.get("/music/collection")
async def music_collection(fresh: bool = False, user: str = Depends(auth)):
    return await music_call(lambda: library.collection(fresh))


@app.get("/music/open")
async def music_open(kind: str, id: str = "", uid: str = "", user: str = Depends(auth)):
    return await music_call(lambda: library.open(kind, id, uid))


@app.get("/music/lyrics")
async def music_lyrics(ref: str, user: str = Depends(auth)):
    return await music_call(lambda: library.lyrics(ref))


@app.post("/music/queue")
async def music_queue(body: MusicQueueIn, user: str = Depends(auth)):
    """Очередь как в приложении Яндекса: включить трек из очереди, «играть следующим», в конец, убрать,
    перемешать, повтор."""
    p = tunes.player

    async def run() -> str:
        if body.action == "jump" and body.index is not None:
            return p.jump(body.index)
        if body.action == "remove" and body.index is not None:
            return p.remove(body.index)
        if body.action in ("next", "add") and body.ref:
            return await library.add(body.ref, body.action == "next")
        if body.action == "shuffle":
            return p.shuffle()
        if body.action == "repeat":
            return p.set_repeat(body.mode)
        raise music.MusicError("не понял, что сделать с очередью")

    text = await music_call(run)
    return {"text": text, **library.state()}


@app.get("/music/search")
async def music_search(q: str, user: str = Depends(auth)):
    if not q.strip():
        return {"tracks": [], "albums": [], "artists": [], "playlists": []}
    return await music_call(lambda: library.search(q.strip()[:100]))


@app.post("/music/like")
async def music_like(body: MusicLikeIn, user: str = Depends(auth)):
    await music_call(lambda: library.like(body.ref, body.on))
    return library.state()


@app.post("/music/dislike")
async def music_dislike(body: MusicLikeIn, user: str = Depends(auth)):
    text = await music_call(lambda: library.dislike(body.ref))
    return {"text": text, **library.state()}


@app.post("/music/wave")
async def music_wave(body: WaveIn, user: str = Depends(auth)):
    text = await music_call(lambda: library.set_wave(body.diversity, body.mood, body.language))
    return {"text": text, **library.state()}


@app.get("/cameras/audio")
async def cameras_audio(ticket: str):
    """Звук IP-камеры в реальном времени (MP3) — отдельно от картинки: включают кнопкой «Звук»."""
    try:
        src, _who = cams.redeem(ticket)
    except cameras_mod.CameraError as e:
        raise HTTPException(403, str(e)) from e
    url = getattr(src.feed, "url", "")
    if src.kind != "ip" or not url:
        raise HTTPException(404, "у этой камеры звука нет")
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-loglevel", "error", "-rtsp_transport", "tcp", "-timeout", "8000000", "-i", url, "-vn",
        "-c:a", "libmp3lame", "-ar", "16000", "-ac", "1", "-b:a", "32k", "-f", "mp3", "-",
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)

    async def body():
        try:
            while chunk := await proc.stdout.read(4096):
                yield chunk
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()

    return StreamingResponse(body(), media_type="audio/mpeg", headers={"Cache-Control": "no-store"})


@app.get("/recordings/snapshots")
async def recordings_snapshots(camera: str = "", user: str = Depends(auth)):
    d = recorder.root / camera / "snapshots" if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", camera or "") else None
    files = sorted((p.name for p in d.glob("*.jpg")), reverse=True)[:60] if d and d.is_dir() else []
    return {"files": files}


@app.get("/recordings/snapshot/{camera}/{name}")
async def recordings_snapshot(camera: str, name: str, t: str = ""):
    if not media_ok(t):
        raise HTTPException(403, "ссылка устарела")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", camera) or not re.fullmatch(r"\d{8}-\d{6}\.jpg", name):
        raise HTTPException(404, "нет такого снимка")
    p = recorder.root / camera / "snapshots" / name
    if not p.is_file():
        raise HTTPException(404, "нет такого снимка")
    return FileResponse(p, media_type="image/jpeg", filename=f"{camera}-{name}")


@app.post("/cameras/ticket")
async def cameras_ticket(body: CameraTicketIn, who: dict = Depends(_owner_only)):
    """Одноразовая ссылка на поток на минуту: <img> не умеет заголовок, а токен в адресе попал бы в журнал."""
    try:
        t = cams.ticket(body.source, who["name"])
    except cameras_mod.CameraError as e:
        raise HTTPException(404, str(e)) from e
    store.log(who["key"], "app", "tool", "camera_watch", {"source": body.source})
    return {"url": f"/cameras/stream?ticket={t}"}


@app.get("/cameras/stream")
async def cameras_stream(ticket: str):
    try:
        src, who = cams.redeem(ticket)
    except cameras_mod.CameraError as e:
        raise HTTPException(403, str(e)) from e

    async def body():
        async for frame in cams.watch(src, who):
            yield cameras_mod.mjpeg_part(frame)

    return StreamingResponse(body(), media_type=f"multipart/x-mixed-replace; boundary={cameras_mod.BOUNDARY}",
                             headers={"Cache-Control": "no-store"})


@app.post("/cameras/{source}/stop")
async def cameras_stop(source: str, user: str = Depends(auth)):
    """Остановить всех, кто смотрит эту камеру (кнопка на плашке «камеру смотрят»)."""
    return {"ok": cams.stop_watching(source)}


@app.websocket("/cameras/ws")
async def cameras_ws(ws: WebSocket):
    """Устройство-камера: {type: hello, id, name} → ядро шлёт {type: viewers, names}; пока names не пуст,
    устройство шлёт JPEG-кадры двоичными сообщениями. {type: stop} — остановить всех зрителей."""
    who = await ws_auth(ws)
    if who is None:
        return
    if who["id"] > 0:
        live.setdefault(who["id"], set()).add(ws)
    src = None
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=WS_AUTH_TIMEOUT))
        if not isinstance(hello, dict) or hello.get("type") != "hello":
            await ws.close(code=4400)
            return

        async def tell(names: list[str]) -> None:
            await ws.send_text(json.dumps({"type": "viewers", "names": names}, ensure_ascii=False))

        src = cams.register(str(hello.get("id", "")), str(hello.get("name", "")), tell)
        bus.publish({"type": "camera", "source": src.id, "name": src.name, "watching": [], "online": True})
        await tell(sorted(set(src.viewers.values())))
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            frame = msg.get("bytes")
            if frame:
                if len(frame) <= cameras_mod.MAX_FRAME and frame.startswith(cameras_mod.SOI):
                    src.push(frame)
                continue
            with contextlib.suppress(ValueError, TypeError):
                if json.loads(msg.get("text") or "{}").get("type") == "stop":
                    if src.id in cams.record:              # «Остановить» на устройстве — и запись тоже
                        cams.set_record(src.id, False)
                        replan_frames()
                    cams.stop_watching(src.id)
    except (WebSocketDisconnect, TimeoutError, ValueError, cameras_mod.CameraError, RuntimeError):
        pass
    finally:
        if src is not None:
            cams.unregister(src)
            bus.publish({"type": "camera", "source": src.id, "name": src.name, "watching": [], "online": False})
        live.get(who["id"], set()).discard(ws)


@app.websocket("/intercom/ws")
async def intercom_ws(ws: WebSocket):
    """Переговорное: {hello, id, name} → {peers}; {call, to} / {hangup}; звук — двоичными PCM16 16 кГц."""
    who = await ws_auth(ws)
    if who is None:
        return
    if who["id"] > 0:
        live.setdefault(who["id"], set()).add(ws)
    peer = None
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=WS_AUTH_TIMEOUT))
        pid = re.sub(r"[^A-Za-z0-9_-]", "", str(hello.get("id", "")))[:40] if isinstance(hello, dict) else ""
        if not pid or hello.get("type") != "hello":
            await ws.close(code=4400)
            return
        peer = await intercom.join(pid, str(hello.get("name", "")), ws.send_text, ws.send_bytes)
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("bytes"):
                await intercom.audio(pid, msg["bytes"])
                continue
            with contextlib.suppress(ValueError, TypeError, AttributeError):
                m = json.loads(msg.get("text") or "{}")
                if m.get("type") == "call":
                    if err := await intercom.call(pid, str(m.get("to", ""))):
                        await ws.send_text(json.dumps({"type": "error", "text": err}, ensure_ascii=False))
                    else:
                        store.log(who["key"], "app", "tool", "intercom_call", {"to": str(m.get("to", ""))})
                elif m.get("type") == "hangup":
                    await intercom.hangup(pid)
    except (WebSocketDisconnect, TimeoutError, ValueError, RuntimeError):
        pass
    finally:
        if peer is not None:
            await intercom.leave(peer)
        live.get(who["id"], set()).discard(ws)


@app.websocket("/voice/ws")
async def voice_ws(ws: WebSocket):
    if await ws_auth(ws):  # голос — только владельцу
        await VoiceSession(ws, voice).run()


@app.websocket("/browser/ws")
async def browser_ws(ws: WebSocket):
    """WebSocket-мост для браузерного расширения `extensions/jarvis-tabs` (только владелец)."""
    if not await ws_auth(ws):
        return
    if ws_mgr is None:
        await ws.close(code=4403)
        return
    ws_mgr.bridge.attach(ws)
    try:
        await ws.send_text(json.dumps({"type": "hello"}))
        while True:
            raw = await ws.receive_text()
            with contextlib.suppress(ValueError):
                msg = json.loads(raw)
                if isinstance(msg, dict):
                    if msg.get("type") == "ping":
                        await ws.send_text(json.dumps({"type": "pong"}))
                    else:
                        ws_mgr.bridge.on_message(msg)
    except (WebSocketDisconnect, OSError, RuntimeError):
        pass
    finally:
        ws_mgr.bridge.detach(ws)


# --- кино и сериалы на телевизоре: история, где остановились, продолжить, новинки, советы ----------------
class WatchKeyIn(BaseModel):
    key: str = ""
    status: str = ""


class WatchListIn(BaseModel):
    title: str = ""
    key: str = ""
    ivi_id: int | None = None
    on: bool = True


class WatchWishIn(BaseModel):
    wish: str = ""


async def watch_call(fn):
    try:
        return await fn()
    except (watching_mod.WatchError, tv.TVError) as e:
        raise HTTPException(400, str(e)) from e


@app.get("/watch/state")
async def watch_state(user: str = Depends(auth)):
    return cinema.state()


@app.post("/watch/refresh")
async def watch_refresh(user: str = Depends(auth)):
    if cinema.enabled:
        await watch_call(cinema.poll)
    return cinema.state()


@app.post("/watch/continue")
async def watch_continue(body: WatchKeyIn, user: str = Depends(auth)):
    show = cinema.show(body.key) if body.key else None
    text = await watch_call(lambda: cinema.resume(show["title"] if show else ""))
    store.log(user, "app", "tool", "watch_continue", {"query": show["title"] if show else ""})
    return {"text": text}


@app.post("/watch/open")
async def watch_open(body: WatchListIn, user: str = Depends(auth)):
    text = await watch_call(lambda: cinema.open_ivi(body.title, body.ivi_id))
    return {"text": text}


@app.post("/watch/status")
async def watch_status(body: WatchKeyIn, user: str = Depends(auth)):
    if body.status == "forget":
        cinema.forget(body.key)
    else:
        try:
            cinema.set_status(body.key, body.status)
        except watching_mod.WatchError as e:
            raise HTTPException(400, str(e)) from e
    return cinema.state()


@app.post("/watch/list")
async def watch_list(body: WatchListIn, user: str = Depends(auth)):
    if body.on:
        item = None
        if body.ivi_id:
            item = next((i for i in cinema.recs.get("items", []) if i.get("ivi_id") == body.ivi_id), None)
        await watch_call(lambda: cinema.remember(body.title, item))
    else:
        cinema.unremember(body.key)
    return cinema.state()


@app.get("/watch/new")
async def watch_new(kind: str = "", user: str = Depends(auth)):
    return {"items": await watch_call(lambda: cinema.novelties(kind))}


@app.post("/watch/recommend")
async def watch_recommend(body: WatchWishIn, user: str = Depends(auth)):
    return await watch_call(lambda: cinema.recommend(body.wish[:200]))
