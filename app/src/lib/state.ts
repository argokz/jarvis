import { isTv } from "./tv";
import { handleMusicOut, type MusicOutEvent } from "./musicOut";
import { probeLan, saveLan, savedLan } from "./lan";
import { reactive } from "vue";
import {
  Api, ApiError, whenLanLost, type AssistantMode, type ChatAttachment, type CodeRun, type CodeStatus, type CodeStep, type Confirmation,
  type JournalEvent, type Message, type PcTelemetry, type Project, type Scenario, type Scheduled, type ShipMode, type SpendingReport,
  type FlowStep, type HomeAction, type HomeItem, type HomeOverview, type Role, type SpeechCheck, type StatusReport,
  type Try, type VoiceTimings, type CameraList,
} from "./api";
import { CameraPublisher, cameraAllowed, deviceId, deviceLabel, saveCameraAllowed, showHere } from "./cameras";
import { IntercomClient, callVolume, type CallState, type Peer } from "./intercom";
import { MicStream, Player, Recorder } from "./audio";
import { HandsFree, type Mode as HandsFreeMode } from "./handsfree";
import { ErrorLog, humanize, toReport } from "./errors";
import { initial as avatarInitial, reduce as avatarReduce } from "./avatar";
import { base, type Conn, forgetConn, loadConn, saveConn, storedElsewhere, wsBareUrl } from "./config";
import {
  appendSteps, CHECK_LIMIT, type CheckState, expireChecks, lastSeq, seedRuns, settleConfirmation, staleRuns, upsertRun,
} from "./code";
import { applyItem, type Before, cacheable, fromCache, optimistic, rollback, snapshot } from "./home";
import { desktop, type Service, type ServiceAction } from "./desktop";
import { Reconnecting, type Status } from "./events";
import { mergeMessages } from "./messages";
import { parseEntry } from "./invite";
import { applyTheme, loadTheme, saveTheme, type ThemeMode } from "./tokens";
import { VoiceClient } from "./voice";

export type VoicePhase = "idle" | "recording" | "thinking" | "speaking";
export type Tab = "chat" | "features" | "home" | "tasks" | "scenarios" | "music" | "cinema" | "cameras" | "projects" | "settings";

const FAST_KEY = "jarvis.fast";
const STEALTH_KEY = "jarvis.stealth_notify";
const ROOM_KEY = "jarvis.device_room";
const ROLE_KEY = "jarvis.role";
/** Роль с прошлого запуска: чтобы жилец не видел на миг интерфейс владельца, пока ядро не ответило. */
function loadRole(): Role | "guest" {
  try {
    const r = localStorage.getItem(ROLE_KEY);
    return r === "resident" || r === "simple" || r === "owner" ? r : "owner";
  } catch {
    return "owner";
  }
}
const HOME_KEY = "jarvis.home";
function loadHome(): HomeOverview | null {
  try {
    return fromCache(localStorage.getItem(HOME_KEY));
  } catch {
    return null;
  }
}
function loadFast(): boolean {
  try {
    return localStorage.getItem(FAST_KEY) === "1";
  } catch {
    return false;
  }
}
function loadStealth(): boolean {
  try {
    return localStorage.getItem(STEALTH_KEY) === "1";
  } catch {
    return false;
  }
}
function loadDeviceRoom(): string {
  try {
    return (localStorage.getItem(ROOM_KEY) ?? "").trim();
  } catch {
    return "";
  }
}

function alertDesktop(title: string, body: string): void {
  if (!state.stealthNotify) {
    void desktop.showWindow();
    return;
  }
  if (typeof Notification !== "undefined" && Notification.permission === "granted") {
    try {
      new Notification(title, { body });
      return;
    } catch {
      /* fallback ниже */
    }
  }
  void desktop.showWindow();
}

export const state = reactive({
  conn: loadConn() as Conn,
  theme: loadTheme() as ThemeMode,
  mode: "normal" as AssistantMode,
  stealthNotify: loadStealth(),
  deviceRoom: loadDeviceRoom(),
  cameraAllow: cameraAllowed(), // эту камеру можно смотреть с других устройств владельца
  cameraWatchers: [] as string[], // кто смотрит камеру этого устройства прямо сейчас (плашка)
  cameraNote: "",
  cameras: null as CameraList | null,
  intercomPeers: [] as Peer[], // свои устройства с открытым приложением — им можно позвонить
  call: null as CallState,
  callTalking: false,
  callVolume: callVolume(),
  callNote: "",
  // «покажи камеру/записи» голосом или в чате: экран «Камеры» открывает нужное (at — чтобы повтор сработал)
  show: null as null | { what: string; camera: string; sound: boolean | null; file?: string; at: number },
  tab: "chat" as Tab,
  // кто подключён: владелец, жилец, простой профиль; guest — токена нет или его не приняли: экран входа
  role: loadRole() as Role | "guest",
  user: "", // имя, под которым владелец выдал доступ
  assistant: "", // имя ассистента от ядра (у простого профиля сводки /status нет)
  fast: loadFast(), // сообщения из чата отвечает быстрая модель и вслух — как голосу
  report: null as StatusReport | null,
  timings: null as VoiceTimings | null,
  spending: null as SpendingReport | null,
  pcTelemetry: null as PcTelemetry | null,
  speechCheck: null as SpeechCheck | null,
  checkingSpeech: false,
  services: [] as Service[],
  home: loadHome(), // до ответа ядра — последний снимок из кэша: вкладка открывается сразу
  homeFresh: false, // снимок уже от ядра, а не из кэша
  homeError: "",
  sheet: "", // устройство, чья карточка открыта (одна на всё приложение)
  homeBusy: "", // служба производителя, которую сейчас опрашиваем
  homePending: {} as Record<string, boolean>, // устройства, чья команда ещё не подтверждена домом
  flow: null as FlowStep | null, // открытый шаг мастера добавления устройства
  flowTitle: "",
  serviceBusy: "",
  autostart: null as boolean | null, // null — оболочки нет или она не умеет автозапуск
  status: "offline" as Status,
  error: "",
  health: "", // сторож ядра: «функция не отвечает»; отдельно от error — следующий запрос его не стирает
  messages: cachedMessages(),   // последние сообщения — сразу из памяти, ядро досылает свежие
  journal: [] as JournalEvent[],
  confirmations: [] as Confirmation[],
  projects: [] as Project[],
  schedule: [] as Scheduled[],
  scenarios: [] as Scenario[],
  scenarioRunning: "",
  scenarioSaid: null as { id: string; text: string } | null,
  sending: false,
  stream: { active: false, text: "", tool: "" }, // живой поток хода агента (шаги и текст по мере генерации)
  // Claude Code: запуски, их шаги (последние 300), проверка песочницы, открытые карточки
  runs: {} as Record<string, CodeRun>,
  steps: {} as Record<string, CodeStep[]>,
  code: null as CodeStatus | null,
  probing: false,
  checks: {} as Record<string, CheckState>, // «Проверить тесты»: ok null — идёт, lost — результат потерялся
  projectSheet: "", // проект, чья карточка открыта
  runSheet: "", // запуск поверх карточки проекта: закрыли — вернулись к проекту
  voice: { phase: "idle" as VoicePhase, transcript: "", phrases: [] as string[], error: "" },
  avatar: avatarInitial(), // окно персонажа: что сейчас в разговоре с любым голосовым клиентом
  // разговор без кнопки: микрофон этого окна слушает всё время и откликается на имя ассистента
  // после запуска выключено: включают нажатием (звуку и микрофону нужен жест, а два слушающих окна
  // или окно вместе со службой jarvis-voice отвечали бы дважды)
  handsfree: { on: false, mode: "off" as HandsFreeMode, level: 0, error: "" },
  notifyOn: true, // системные уведомления на этом устройстве (Android)
  notifyBridge: false,
});

export const api = new Api(() => state.conn);
export const player = new Player(); // окно персонажа берёт у него громкость ответа для рта
const recorder = new Recorder();


function handleEvent(e: any): void {
  if (e.type === "hello") {
    state.confirmations = e.pending ?? [];
    if (e.show) handleEvent(e.show); // «покажи камеру» пришла, пока приложение ещё запускалось
    // пока связи не было, события дома и расписания терялись: плитки и звонки могли устареть
    if (state.home) refreshHomeSoon();
    if (e.runs) state.runs = seedRuns(state.runs, e.runs);
    if (state.role === "owner") {
      void refreshMessages(); // разговор видит только владелец
      void refreshSchedule();
      void syncRuns(); // связь могла пропадать: шаги и состояния за это время
      void refreshCode(); // проба песочницы могла закончиться, пока связи не было
      // событие code_check без связи теряется: идущие проверки помечаем, придёт результат — перезапишет
      state.checks = expireChecks(state.checks, Date.now() / 1000, true);
    }
  } else if (e.type === "journal") {
    const ev = e as JournalEvent;
    state.journal = [ev, ...state.journal.filter((j) => j.id !== ev.id)].slice(0, 300);
    if (ev.kind === "tool" && /Write|Edit/.test(ev.name) && ev.text.includes("10_Projects")) {
      void refreshProjects(); // заметка проекта изменилась — обновляем реестр
    }
    if (ev.kind === "tool" && ev.name.includes("schedule_")) void refreshSchedule();
    if (ev.kind === "tool" && ev.name.includes("scenario_save")) void refreshScenarios();
    if ((ev.kind === "user" || ev.kind === "assistant") && !ev.channel?.endsWith("-agent") && ev.text) {
      state.messages = mergeMessages(state.messages, [
        {
          id: ev.id, ts: ev.ts, channel: ev.channel, role: ev.kind, text: ev.text,
          ...(ev.cost_usd ? { cost_usd: ev.cost_usd } : {}),
        },
      ]);
      if (ev.kind === "assistant") state.stream = { active: false, text: "", tool: "" };
    }
  } else if (e.type === "chat_stream") {
    if (e.phase === "start") state.stream = { active: true, text: "", tool: "" };
    else if (e.phase === "tool") state.stream = { ...state.stream, active: true, tool: String(e.label ?? e.tool ?? "") };
    else if (e.phase === "delta") state.stream = { ...state.stream, active: true, text: String(e.text ?? "") };
    else if (e.phase === "done") state.stream = { active: false, text: "", tool: "" };
  } else if (e.type === "confirm") {
    alertDesktop("Jarvis: нужно подтверждение", String(e.title ?? ""));
    const { type: _t, ...c } = e;
    state.confirmations = [...state.confirmations.filter((x) => x.id !== c.id), c as Confirmation];
  } else if (e.type === "confirm_resolved") {
    state.confirmations = state.confirmations.filter((x) => x.id !== e.id);
  } else if (e.type === "home") {
    // живые состояния: ядро пересылает изменения из Home Assistant
    if (e.reload || !state.home || !applyItem(state.home.items, e.item as HomeItem)) refreshHomeSoon();
    else if (e.item) settle((e.item as HomeItem).entity_id); // дом подтвердил — команда больше не «ждёт»
  } else if (e.type === "mode") {
    state.mode = (e.mode as AssistantMode) || "normal";
  } else if (e.type === "voice") {
    state.avatar = avatarReduce(state.avatar, e, Date.now());
  } else if (e.type === "health") {
    state.health = String(e.text ?? ""); // сторож ядра: функция перестала отвечать; пустой текст — вернулась
    void refreshStatus();
  } else if (e.type === "code_run") {
    const { runs, changed } = upsertRun(state.runs, e.run as CodeRun);
    state.runs = runs;
    if (changed) void refreshProjects(); // плашка запуска на карточке проекта
  } else if (e.type === "code_step") {
    const step = e as CodeStep & { type: string };
    state.steps = { ...state.steps, [step.run_id]: appendSteps(state.steps[step.run_id] ?? [], [step]) };
  } else if (e.type === "code_probe") {
    state.probing = false;
    stopProbeWatch();
    void refreshCode();
  } else if (e.type === "code_check") {
    state.checks = { ...state.checks, [e.project]: { ok: !!e.ok, tail: String(e.tail ?? "") } };
  } else if (e.type === "show" && state.role === "owner") {
    const visible = typeof document === "undefined" || document.visibilityState === "visible";
    const here = showHere(e, {
      label: deviceLabel(navigator.userAgent, Math.min(screen.width, screen.height), state.deviceRoom, isTv()),
      desktop: desktop.present && !desktop.mobile,
      visible,
    });
    if (here) {
      state.tab = "cameras";
      state.show = { what: String(e.what), camera: String(e.camera ?? ""), sound: e.sound ?? null, file: e.file, at: Date.now() };
      if (desktop.present) void desktop.showWindow(); // окно ПК из трея — вперёд
    }
  } else if (e.type === "music_out" && e.device === deviceId()) {
    handleMusicOut(e as unknown as MusicOutEvent, base(state.conn)); // музыка Jarvis — здесь, на устройстве
  } else if (e.type === "camera") {
    if (state.cameras) void refreshCameras(); // камера появилась, пропала или её начали смотреть
  } else if (e.type === "alert") {
    if (e.state === "ringing") alertDesktop("Jarvis", String(e.text ?? "Сработал сигнал"));
    void refreshSchedule(); // сработало, выключили или отложили — список изменился
  }
}

const events = new Reconnecting(
  () => wsBareUrl(state.conn, "/events/ws"),
  handleEvent,
  (s) => (state.status = s),
  () => void connect(), // токен больше не принимают — выясняем, что случилось
  () => state.conn.token,
);
let hiddenSince = 0;
if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) hiddenSince = Date.now();
    else if (hiddenSince) {
      events.resumed(Date.now() - hiddenSince);
      hiddenSince = 0;
    }
  });
}
const voice = new VoiceClient(
  () => wsBareUrl(state.conn, "/voice/ws"),
  {
    transcript: (t, wake) => {
      hands.transcript(!!wake, Date.now());
      if (wake && state.voice.phase === "idle") state.voice.phase = "thinking"; // обращение без кнопки
      state.voice.transcript = t || "(не расслышал)";
    },
    wake: () => hands.wake(Date.now()),
    ignored: () => hands.ignored(Date.now()),
    phrase: (t) => state.voice.phrases.push(t),
    audio: (pcm, rate) => {
      state.voice.phase = "speaking";
      player.play(pcm, rate);
    },
    error: (t) => {
      hands.error(Date.now());
      state.voice.error = t; // ядро уже прислало понятный текст
      void errors.report({ level: "warn", where: "voice-core", message: t });
    },
    done: (info) => {
      hands.done(info?.followup, Date.now());
      const wait = () => {
        if (player.playing) setTimeout(wait, 200);
        else if (state.voice.phase !== "recording") resetVoice();
      };
      wait();
    },
    barge: ({ command, stop }) => {
      player.stop();
      voice.cancel();
      hands.barged(stop, command, Date.now());
      resetVoice();
      if (!stop && command.trim()) {
        state.voice.transcript = command;
        state.voice.phase = "thinking";
        void voice.sendText(command).catch(handsFailed);
      }
    },
  },
  undefined,
  () => state.conn.token,
  () => state.deviceRoom,
);

// --- разговор без кнопки -------------------------------------------------------------------------

const mic = new MicStream();
// Фраза не ушла (ядро перезапускалось, связь пропала): ухо возвращается к ожиданию имени — иначе окно
// оставалось в «проверке» до выключения уха.
function handsFailed(e: unknown): void {
  hands.error(Date.now());
  if (state.voice.phase === "thinking") state.voice.phase = "idle";
  fail("handsfree", e, (m) => (state.handsfree.error = m));
}
const hands = new HandsFree({
  sendPassive: (pcm) => void voice.sendPassive(pcm).catch(handsFailed),
  sendCommand: (pcm) => {
    state.voice.phase = "thinking";
    void voice.sendAudio(pcm).catch(handsFailed);
  },
  sendBarge: (pcm) => void voice.sendBarge(pcm).catch(() => {}),
  playing: () => player.playing,
  chime: () => player.chime(),
  onMode: (mode) => (state.handsfree.mode = mode),
});
let handsTimer: ReturnType<typeof setInterval> | undefined;

/** Включить или выключить разговор без кнопки на этом устройстве (запоминается). */
type AndroidBridges = {
  JarvisScreen?: { keepOn(on: boolean): void };
  JarvisNotify?: { start(server: string, token: string): void; stop(): void; enabled(): boolean };
};
const android = () => globalThis as AndroidBridges;
const HANDS_KEY = "jarvis.handsfree.always";
const NOTIFY_KEY = "jarvis.notify";
const remember = (key: string, on: boolean) => {
  try {
    localStorage.setItem(key, on ? "1" : "0");
  } catch {
    /* не критично */
  }
};
const recalled = (key: string, dflt: boolean) => {
  try {
    const v = localStorage.getItem(key);
    return v === null ? dflt : v === "1";
  } catch {
    return dflt;
  }
};

/** Экран не гаснет, пока камеру смотрят/пишут или включено «Слушать» (планшет как умный дисплей). */
export function syncKeepOn(): void {
  android().JarvisScreen?.keepOn(state.cameraWatchers.length > 0 || state.handsfree.on);
}

/** Системные уведомления Android: фоновая служба с адресом ядра и токеном этого устройства. */
export function syncNotify(): void {
  const bridge = android().JarvisNotify;
  if (!bridge) return;
  if (state.notifyOn && state.role === "owner" && state.conn.token) bridge.start(state.conn.server, state.conn.token);
  else bridge.stop();
}

export function setNotify(on: boolean): void {
  state.notifyOn = on;
  remember(NOTIFY_KEY, on);
  syncNotify();
}

export async function setHandsFree(on: boolean): Promise<void> {
  state.handsfree.error = "";
  state.handsfree.on = on;
  remember(HANDS_KEY, on); // «Слушать» — до выключения: после перезапуска приложения включится само
  syncKeepOn();
  if (!on) {
    hands.stop();
    clearInterval(handsTimer);
    await mic.stop();
    state.handsfree.level = 0;
    return;
  }
  if (mic.active) return;
  try {
    player.unlock(); // звук ответа и сигнал «слушаю» — после жеста пользователя
    await mic.start((frame) => {
      hands.feed(frame, Date.now());
      state.handsfree.level = hands.level;
    });
    hands.start();
    handsTimer = setInterval(() => hands.tick(Date.now()), 150);
  } catch (e) {
    state.handsfree.on = false;
    syncKeepOn();
    hands.stop();
    fail("handsfree", e, (m) => (state.handsfree.error = m));
  }
}

function resetVoice(): void {
  state.voice.phase = "idle";
  state.voice.transcript = "";
  state.voice.phrases = [];
}

async function guard<T>(fn: () => Promise<T>, where = "api"): Promise<T | undefined> {
  try {
    state.error = "";
    return await fn();
  } catch (e) {
    state.error = e instanceof ApiError && e.status ? e.message : humanize(e);
    // 401/403 — ответ ядра по делу, а не сбой; остальное — в журнал для разбора
    if (!(e instanceof ApiError && (e.status === 401 || e.status === 403))) void errors.report(toReport(where, e, undefined, "warn"));
    return undefined;
  }
}

/** Журнал ошибок приложения: уходит в ядро (data/logs/client.jsonl), без связи копится и отправляется позже. */
export const errors = new ErrorLog(
  async (entry) => void (await api.clientLog(entry)),
  undefined,
  () => ({
    role: state.role,
    window: (globalThis as { __TAURI_INTERNALS__?: { metadata?: { currentWindow?: { label?: string } } } })
      .__TAURI_INTERNALS__?.metadata?.currentWindow?.label ?? "browser",
    url: typeof location === "undefined" ? "" : location.href,
    ua: typeof navigator === "undefined" ? "" : navigator.userAgent,
  }),
);

/** Ошибка, которую видит человек: понятный текст на экране, подробности — в журнал. */
export function fail(where: string, e: unknown, show: (text: string) => void = (text) => (state.error = text)): void {
  show(humanize(e));
  void errors.report(toReport(where, e));
}

/** Один и тот же запрос, пока он в пути (или только что пришёл), не повторяем: при запуске его просили
 * и загрузка, и событие «hello» — по медленной связи это лишние полсекунды. */
const inflight = new Map<string, { done: number; p: Promise<void> }>();
function once(key: string, fn: () => Promise<void>, fresh = 1500): Promise<void> {
  const hit = inflight.get(key);
  // ещё в пути (done = 0) или пришёл только что — тот же ответ
  if (hit && (!hit.done || Date.now() - hit.done < fresh)) return hit.p;
  const entry = { done: 0, p: Promise.resolve() };
  entry.p = fn().finally(() => (entry.done = Date.now()));
  inflight.set(key, entry);
  return entry.p;
}

const MSG_CACHE = "jarvis.messages";
// вызывается при создании state, раньше объявления MSG_CACHE выше по файлу — поэтому ключ строкой
function cachedMessages(): Message[] {
  try {
    const raw = JSON.parse(typeof localStorage === "undefined" ? "[]" : localStorage.getItem("jarvis.messages") ?? "[]");
    return Array.isArray(raw) ? raw : [];
  } catch {
    return [];
  }
}

export function refreshMessages(): Promise<void> {
  return once("messages", async () => {
    const list = await guard(() => api.messages(150));
    if (!list) return;
    state.messages = mergeMessages(state.messages, list);
    try {
      localStorage.setItem(MSG_CACHE, JSON.stringify(state.messages.slice(-60)));
    } catch {
      /* память переполнена — без кэша */
    }
  });
}

export function refreshProjects(): Promise<void> {
  return once("projects", async () => {
    const projects = await guard(() => api.projects());
    if (projects) state.projects = projects;
  });
}

export function refreshSchedule(): Promise<void> {
  return once("schedule", async () => {
    const schedule = await guard(() => api.schedule());
    if (schedule) state.schedule = schedule;
  });
}

/** Выключить звенящее, отложить на 10 минут или отменить запланированное. */
export async function scheduleAction(id: number, action: "stop" | "snooze" | "cancel"): Promise<void> {
  await guard(() =>
    action === "stop" ? api.scheduleStop(id) : action === "snooze" ? api.scheduleSnooze(id) : api.scheduleCancel(id),
  );
  await refreshSchedule();
}

export async function refreshScenarios(): Promise<void> {
  const scenarios = await guard(() => api.scenarios());
  if (scenarios) state.scenarios = scenarios;
}

/** Запустить сценарий кнопкой; что он сказал — показываем под ним. */
export async function runScenario(id: string): Promise<void> {
  state.scenarioRunning = id;
  state.scenarioSaid = null;
  try {
    const r = await guard(() => api.scenarioRun(id));
    if (r) state.scenarioSaid = { id, text: r.text };
    void refreshSchedule(); // шаг сценария мог поставить таймер или будильник
  } finally {
    state.scenarioRunning = "";
  }
}

export async function enableScenario(id: string, enabled: boolean): Promise<void> {
  const updated = await guard(() => api.scenarioEnable(id, enabled));
  if (updated) state.scenarios = state.scenarios.map((s) => (s.id === id ? updated : s));
  else await refreshScenarios();
}

export async function refreshAll(): Promise<void> {
  // всё сразу, а не цепочкой: по медленной связи каждый лишний шаг — ещё полсекунды до готового экрана
  const [journal, confirmations] = await Promise.all([
    guard(() => api.journal(150)),
    guard(() => api.confirmations()),
    refreshProjects(),
    refreshSchedule(),
    refreshMessages(),
  ]);
  if (journal) state.journal = journal;
  if (confirmations) state.confirmations = confirmations;
}

export async function refreshStatus(): Promise<void> {
  const report = await guard(() => api.status());
  if (report) state.report = report;
  if (state.role === "owner") {
    try {
      const m = await api.mode();
      state.mode = m.mode;
    } catch {
      /* старое ядро без /mode */
    }
  }
}

export async function switchMode(mode: AssistantMode): Promise<void> {
  const prev = state.mode;
  state.mode = mode;
  try {
    await api.setMode(mode);
  } catch (e) {
    state.mode = prev;
    state.error = e instanceof Error ? e.message : String(e);
  }
}

export async function refreshTimings(): Promise<void> {
  try {
    state.timings = await api.voiceTimings(50);
  } catch {
    /* замеры — дополнение к сводке */
  }
}

export async function refreshSpending(days = 14): Promise<void> {
  try {
    state.spending = await api.spending(days);
  } catch {
    /* аналитика — дополнение к сводке */
  }
}

export async function refreshPcTelemetry(): Promise<void> {
  try {
    state.pcTelemetry = await api.pcTelemetry();
  } catch {
    /* телеметрия — дополнение к сводке */
  }
}

export function setTheme(mode: ThemeMode): void {
  state.theme = mode;
  saveTheme(mode);
  if (typeof document !== "undefined") applyTheme(document.documentElement, mode);
}

export async function setStealthNotify(on: boolean): Promise<void> {
  if (on && typeof Notification !== "undefined" && Notification.permission === "default") {
    try {
      await Notification.requestPermission();
    } catch {
      /* браузер без разрешений */
    }
  }
  state.stealthNotify = on;
  try {
    localStorage.setItem(STEALTH_KEY, on ? "1" : "0");
  } catch {
    /* не критично */
  }
}

export function setDeviceRoom(room: string): void {
  const clean = room.trim().slice(0, 60);
  state.deviceRoom = clean;
  voice.setRoom(clean);
  try {
    if (clean) localStorage.setItem(ROOM_KEY, clean);
    else localStorage.removeItem(ROOM_KEY);
  } catch {
    /* не критично */
  }
}

/** Синтез фразы и её распознавание обратно — проверка обоих серверов речи без микрофона. */
export async function checkSpeech(): Promise<void> {
  state.checkingSpeech = true;
  try {
    state.speechCheck = (await guard(() => api.speechCheck())) ?? null;
  } finally {
    state.checkingSpeech = false;
  }
}

async function homeCall<T>(fn: () => Promise<T>): Promise<T | undefined> {
  try {
    state.homeError = "";
    return await fn();
  } catch (e) {
    state.homeError = e instanceof Error ? e.message : String(e);
    return undefined;
  }
}

export async function refreshHome(): Promise<void> {
  const home = await homeCall(() => api.home());
  if (!home) return;
  state.home = home;
  state.homeFresh = true;
  try {
    localStorage.setItem(HOME_KEY, cacheable(home));
  } catch {
    /* кэш — удобство, не обязанность */
  }
}

let homeTimer: ReturnType<typeof setTimeout> | undefined;
/** Состав дома изменился или связь вернулась: перечитать снимок, но не чаще раза в треть секунды. */
function refreshHomeSoon(): void {
  clearTimeout(homeTimer);
  homeTimer = setTimeout(() => void refreshHome(), 300);
}

const CONFIRM_MS = 5000; // сколько ждать от дома подтверждения команды
const waiting = new Map<string, { timer: ReturnType<typeof setTimeout>; expect: boolean | null; name: string }>();

function settle(entity: string): void {
  const w = waiting.get(entity);
  if (w) clearTimeout(w.timer);
  waiting.delete(entity);
  const { [entity]: _done, ...rest } = state.homePending;
  state.homePending = rest;
}

/**
 * Команда устройству: строка меняется сразу, команда уходит ядру. Ядро отказало — строка возвращается
 * с причиной. Дом не подтвердил за пять секунд — перечитываем снимок и говорим, если вышло иначе.
 */
export async function homeAct(item: HomeItem, action: HomeAction, value?: number, was?: Before): Promise<void> {
  const entity = item.entity_id;
  const before: Before = was ?? snapshot(item); // was — состояние до протяжки: плитка уже менялась под пальцем
  const expect = optimistic(item, action, value);
  settle(entity);
  state.homePending = { ...state.homePending, [entity]: true };
  try {
    state.homeError = "";
    await api.homeAct(entity, action, value);
  } catch (e) {
    rollback(item, before);
    settle(entity);
    state.homeError = `${item.name}: ${e instanceof Error ? e.message : String(e)}`;
    return;
  }
  const timer = setTimeout(async () => {
    settle(entity);
    await refreshHome();
    const now = state.home?.items.find((i) => i.entity_id === entity);
    if (expect !== null && now && now.on !== expect) state.homeError = `${item.name}: дом не подтвердил команду`;
  }, CONFIRM_MS);
  waiting.set(entity, { timer, expect, name: item.name });
}

/** Название, комната, имена для голоса. Возвращает текст ошибки или пустую строку. */
export async function homeSettings(
  item: HomeItem,
  patch: { name?: string; area_id?: string; new_area?: string; aliases?: string[] },
): Promise<string> {
  if (!Object.keys(patch).length) return ""; // менять нечего — ядро ответило бы «нечего менять»
  try {
    await api.homeSettings(item.entity_id, patch);
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
  await refreshHome(); // карточка и плитка берут строку из снимка по entity_id — новое имя и комната видны сразу
  return "";
}

/** Своя голосовая команда: фразы и шаги сохраняются сценарием в vault. Возвращает текст ошибки или пустую строку. */
export async function createCommand(name: string, phrases: string[], steps: unknown[]): Promise<string> {
  return saveScenario({ name, phrases, steps });
}

export async function saveScenario(body: {
  name: string;
  phrases: string[];
  schedule?: string;
  without_name?: boolean;
  steps: unknown[];
}): Promise<string> {
  try {
    await api.scenarioCreate(body);
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
  await refreshScenarios();
  return "";
}

export async function deleteScenario(id: string): Promise<string> {
  try {
    await api.scenarioDelete(id);
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
  state.scenarios = state.scenarios.filter((s) => s.id !== id);
  return "";
}

export async function scenarioPhrases(id: string, phrases: string[], withoutName: boolean): Promise<string> {
  try {
    const updated = await api.scenarioPhrases(id, phrases, withoutName);
    state.scenarios = state.scenarios.map((s) => (s.id === id ? updated : s));
    return "";
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
}

/** Открыть или закрыть устройство голосовому ассистенту. Возвращает текст ошибки или пустую строку. */
export async function homeExpose(item: HomeItem, exposed: boolean): Promise<string> {
  try {
    await api.homeExpose(item.entity_id, exposed);
  } catch (e) {
    // перечитанный снимок сбросил бы state.homeError — причину отдаём вызвавшему
    const error = e instanceof Error ? e.message : String(e);
    await refreshHome();
    return error;
  }
  item.exposed = exposed;
  return "";
}

/** Опросить службу производителя заново: так появляются устройства, добавленные в её приложении. */
export async function homeReload(entry: string): Promise<void> {
  state.homeBusy = entry;
  try {
    await homeCall(() => api.homeReload(entry));
    await new Promise((r) => setTimeout(r, 2500)); // служба поднимается и опрашивает облако
    await refreshHome();
  } finally {
    state.homeBusy = "";
  }
}

export async function flowOpen(id: string, title: string): Promise<void> {
  state.flowTitle = title;
  state.flow = (await homeCall(() => api.homeFlow(id))) ?? null;
}

export async function flowAnswer(data: Record<string, unknown>): Promise<void> {
  if (!state.flow) return;
  const next = await homeCall(() => api.homeFlowAnswer(state.flow!.flow_id, data));
  if (next) state.flow = next;
}

export function flowClose(): void {
  state.flow = null;
  void refreshHome();
}

export async function refreshDesktop(): Promise<void> {
  [state.services, state.autostart] = await Promise.all([desktop.services(), desktop.autostart()]);
}

export async function serviceAction(unit: string, action: ServiceAction): Promise<void> {
  state.serviceBusy = unit;
  try {
    state.services = await desktop.serviceAction(unit, action);
  } catch (e) {
    state.error = e instanceof Error ? e.message : String(e);
  } finally {
    state.serviceBusy = "";
  }
  setTimeout(() => void refreshStatus(), 1500); // служба поднимается не мгновенно
}

export async function setAutostart(on: boolean): Promise<void> {
  await desktop.setAutostart(on);
  state.autostart = await desktop.autostart();
}

/**
 * На ПК с ядром оболочка сама знает адрес и токен: вводить их руками не нужно и хранить в окне — тоже.
 * Сохранённое вручную подключение к другому ядру остаётся в силе, пока владелец не попросит локальное (force).
 */
export async function adoptLocal(force = false): Promise<boolean> {
  const local = await desktop.localConn();
  if (!local?.token || (!force && storedElsewhere(local))) {
    if (!force && !state.conn.token && state.conn.server && desktop.present) {
      const saved = await desktop.keyringLoad();
      if (saved) {
        state.conn = { server: state.conn.server, token: saved };
        return true;
      }
    }
    return false;
  }
  state.conn = local;
  forgetConn();
  return true;
}

function setRole(role: Role | "guest"): void {
  state.role = role;
  try {
    localStorage.setItem(ROLE_KEY, role === "guest" ? "owner" : role);
  } catch {
    /* не критично */
  }
}

/** Пришли домой (или ушли): проверяем домашний адрес ядра и переключаем запросы и ленты. */
export async function useLanIfHome(): Promise<void> {
  const lan = savedLan();
  const home = !!lan && (await probeLan(lan));
  const next = home ? lan : "";
  if ((state.conn.lan ?? "") === next) return;
  state.conn.lan = next;
  if (state.conn.token) events.restart();
}
whenLanLost(() => {
  if (state.conn.token) events.restart();
});
if (typeof window !== "undefined") {
  window.addEventListener("online", () => void useLanIfHome());
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") void useLanIfHome();
  });
}

export function connect(): void {
  void errors.flush(); // ошибки, накопленные без связи
  if (!state.conn.token) {
    // Без доступа — экран входа, а не настройки владельца с полем «Токен»: новый человек на телефоне
    // видел именно их. Владелец входит там же («Я владелец»), а на своём ПК — сам (adoptLocal).
    setRole("guest");
    return;
  }
  // Владелец на этом устройстве уже входил — не ждём ответа /me, грузим всё параллельно с ним
  const early = state.role === "owner";
  void (async () => {
    // дома — сразу напрямую (проверка домашнего адреса — доли секунды; вне дома она просто не ответит)
    const lan = savedLan();
    if (lan && !state.conn.lan && (await probeLan(lan))) state.conn.lan = lan;
    if (early) {
      events.restart();
      void refreshAll();
      void refreshStatus();
      void refreshCode();
    }
    let who: Awaited<ReturnType<typeof api.me>> | undefined;
    try {
      who = await api.me(); // по роли решаем, что этому подключению показывать и запрашивать
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        events.stop();
        setRole("guest"); // токен не принят или доступ отозвали — экран входа
        state.error = "Доступ не действует: войдите по новому коду от владельца.";
        return;
      }
      state.error = e instanceof Error ? e.message : String(e); // ядро недоступно — пробуем ленту, она переподключится сама
    }
    if (who?.lan !== undefined && who.lan !== savedLan()) {
      saveLan(who.lan);                                    // ядро сообщило свой домашний адрес
      void useLanIfHome();
    }
    if (who) {
      if (who.role !== state.role && who.role === "resident") state.tab = "home"; // только что вошёл жилец
      setRole(who.role);
      state.user = who.user;
      state.assistant = who.name;
    }
    if (!early || state.role !== "owner") events.restart();
    if (state.role === "simple") {
      void refreshHome(); // остального простому профилю ядро не отдаст
      return;
    }
    if (state.role === "resident") {
      if (state.tab !== "home" && state.tab !== "scenarios" && state.tab !== "settings") state.tab = "home";
      void refreshHome();
      void refreshScenarios();
      void refreshSchedule();
      return;
    }
    if (!early) {
      void refreshAll();
      void refreshStatus(); // имя ассистента нужно подсказкам на всех вкладках
      void refreshCode();
    }
    syncCamera();
    state.notifyOn = recalled(NOTIFY_KEY, true);
    state.notifyBridge = !!android().JarvisNotify;
    syncNotify();
    if (recalled(HANDS_KEY, false) && !state.handsfree.on) void setHandsFree(true); // слушал до закрытия — слушает снова
  })();
}

// --- камеры ------------------------------------------------------------------------------------------
const camera = new CameraPublisher({
  url: () => wsBareUrl(state.conn, "/cameras/ws"),
  token: () => state.conn.token,
  name: () => deviceLabel(navigator.userAgent, Math.min(screen.width, screen.height), state.deviceRoom, isTv()),
  onViewers: (names) => {
    state.cameraWatchers = names;
    syncKeepOn(); // Android: пока смотрят или пишут — экран не гаснет, иначе приложение засыпает и камера обрывается
  },
  onError: (text) => (state.cameraNote = text),
});

const myLabel = () => deviceLabel(navigator.userAgent, Math.min(screen.width, screen.height), state.deviceRoom, isTv());
const intercom = new IntercomClient({
  url: () => wsBareUrl(state.conn, "/intercom/ws"),
  token: () => state.conn.token,
  id: () => deviceId(),
  name: myLabel,
  onPeers: (p) => (state.intercomPeers = p),
  onCall: (c) => {
    state.call = c;
    state.callTalking = false;
    if (c) state.callNote = "";
  },
  onNote: (t) => (state.callNote = t),
  onIncoming: () => void (desktop.present && desktop.showWindow()),
});
export const callDevice = (id: string) => {
  state.callNote = "";
  intercom.dial(id);
};
export const hangUp = () => intercom.hangup();
export function setCallVolume(v: number): void {
  state.callVolume = intercom.volume(v);
}
export function callTalk(on: boolean): void {
  state.callTalking = on;
  intercom.talk(on);
}

/** Публиковать камеру, только если здесь разрешено и вошёл владелец (смотреть может только он). */
export function syncCamera(): void {
  if (state.cameraAllow && state.role === "owner" && state.conn.token) camera.start();
  else camera.stop();
  // переговорное — на всех устройствах владельца: позвонить можно туда, где открыто приложение
  if (state.role === "owner" && state.conn.token) intercom.start();
  else intercom.stop();
}

export function setCameraAllow(on: boolean): void {
  state.cameraAllow = on;
  state.cameraNote = "";
  saveCameraAllowed(on);
  syncCamera();
}

/** Плашка «камеру смотрят» → Остановить: всех зрителей отключаем сразу. */
export function stopCameraWatchers(): void {
  camera.kick();
}

export async function refreshCameras(): Promise<void> {
  const got = await guard(() => api.cameras());
  if (got) state.cameras = got;
}

export async function setPcCamera(allow: boolean): Promise<void> {
  const got = await guard(() => api.cameraPc(allow));
  if (got) state.cameras = got;
}

/** Полный адрес потока для <img>: ссылка с одноразовым билетом. */
export async function cameraStreamUrl(source: string): Promise<string> {
  const { url } = await api.cameraTicket(source);
  return base(state.conn) + url;
}

/** Вход по коду от владельца: код меняется на постоянный токен этого устройства. Возвращает ошибку или "". */
export async function signIn(server: string, code: string): Promise<string> {
  const conn = { server: server.trim(), token: "" };
  try {
    const got = await new Api(() => conn).redeem(code);
    updateConn({ server: conn.server, token: got.token });
    state.error = "";
    return "";
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
}

/**
 * Единственная точка входа: код, ссылка-приглашение (из QR) или токен владельца — в одно поле.
 * Возвращает текст ошибки или пустую строку.
 */
export async function signInEntry(server: string, text: string): Promise<string> {
  const entry = parseEntry(text, server.trim());
  if (!entry) return "Не похоже ни на код (8 знаков), ни на ссылку-приглашение, ни на токен.";
  if (!entry.server) return "Укажите адрес ядра.";
  if ("code" in entry) return signIn(entry.server, entry.code);
  const conn = { server: entry.server, token: entry.token };
  try {
    await new Api(() => conn).me(); // токен проверяем до того, как запомнить
    updateConn(conn);
    state.error = "";
    return "";
  } catch (e) {
    return e instanceof ApiError && e.status === 401 ? "Токен не подошёл." : e instanceof Error ? e.message : String(e);
  }
}

/** Выйти: забыть токен на этом устройстве (доступ у владельца остаётся, пока он его не заберёт). */
export function signOut(): void {
  events.stop();
  camera.stop();
  intercom.stop();
  android().JarvisNotify?.stop();
  voice.close();
  state.conn = { server: state.conn.server, token: "" };
  saveConn(state.conn);
  if (desktop.present) void desktop.keyringClear();
  setRole("guest");
}

/** Произнести фразу на колонке. Возвращает текст ошибки или пустую строку. */
export async function homeSay(item: HomeItem, text: string): Promise<string> {
  try {
    await api.homeSay(item.entity_id, text);
    return "";
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
}

/** Нажать кнопку пульта Android TV. Возвращает текст ошибки или пустую строку. */
export async function homeRemote(item: HomeItem, command: string, repeats = 1): Promise<string> {
  try {
    await api.homeRemote(item.entity_id, command, repeats);
    return "";
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
}

/** Запустить приложение или видео YouTube на телевизоре Android TV. */
export async function homeApp(item: HomeItem, app: string): Promise< { title: string; error: string } > {
  try {
    const r = await api.homeApp(item.entity_id, app);
    if (!item.on) item.on = true;
    return { title: r.title, error: "" };
  } catch (e) {
    return { title: "", error: e instanceof Error ? e.message : String(e) };
  }
}

/** Кнопка «Позвать» простого профиля: владелец получит уведомление. */
export async function callHelp(): Promise<string> {
  try {
    const r = await api.help();
    return r.repeated ? "Уже позвали — подождите немного." : "Позвали. Сейчас подойдут.";
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
}

export function updateConn(c: Conn): void {
  const next = { server: c.server.trim(), token: c.token.trim() };
  state.conn = next;
  if (desktop.present && next.token) {
    void desktop.keyringSave(next.token).then((stored) => {
      // Если системный Keyring ОС сохранил токен — в localStorage держим только адрес сервера
      saveConn(stored ? { server: next.server, token: "" } : next);
    });
  } else {
    saveConn(next);
  }
  voice.close();
  connect();
}

export async function sendText(text: string, attachments?: ChatAttachment[]): Promise<void> {
  state.sending = true;
  state.stream = { active: true, text: "", tool: "" };
  try {
    const r = await guard(() => api.chat(text, attachments));
    if (r?.is_error) state.error = r.text;
    await refreshMessages(); // на случай, если лента событий отваливалась
  } finally {
    state.sending = false;
    state.stream = { active: false, text: "", tool: "" };
  }
}

export async function cancelChat(): Promise<void> {
  try {
    await api.chatCancel();
  } catch {
    /* уже завершился */
  }
}

/**
 * Ответ на подтверждение. Ядро не приняло ответ — карточка остаётся, список перечитываем.
 * Ошибка возвращается текстом для самой карточки: общая строка ошибки бывает скрыта под карточкой запуска.
 */
export async function resolveConfirmation(id: string, approve: boolean): Promise<string> {
  const got = await settleConfirmation(state.confirmations, id, () => api.resolve(id, approve), () => api.confirmations());
  state.confirmations = got.list;
  return got.error;
}

// ── Claude Code ──────────────────────────────────────────────────────────────

const message = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** Вызов, чья ошибка уходит в карточку, а не в общую строку: возвращает текст ошибки или "". */
async function attempt(fn: () => Promise<unknown>): Promise<string> {
  try {
    await fn();
    return "";
  } catch (e) {
    return message(e);
  }
}

export function refreshCode(): Promise<void> {
  return once("code", async () => {
    try {
      state.code = await api.codeStatus();
      if (typeof state.code.probing === "boolean") state.probing = state.code.probing; // ядро знает точно
    } catch {
      state.code = null; // ядро без запусков кода — просто не показываем блок
    }
    if (!state.probing) stopProbeWatch();
  });
}

// Проба идёт минуты; если событие code_probe потеряется, «Проверяю…» не должно висеть вечно:
// пока проба идёт, раз в PROBE_POLL перечитываем /code/status, а через PROBE_LIMIT сдаёмся.
const PROBE_POLL = 20_000;
const PROBE_LIMIT = 15 * 60_000;
let probeWatch: ReturnType<typeof setInterval> | undefined;
let probeSince = 0;
function stopProbeWatch(): void {
  clearInterval(probeWatch);
  probeWatch = undefined;
}
function startProbeWatch(): void {
  stopProbeWatch();
  probeSince = Date.now();
  probeWatch = setInterval(() => {
    if (Date.now() - probeSince > PROBE_LIMIT) {
      state.probing = false;
      stopProbeWatch();
    }
    void refreshCode();
  }, PROBE_POLL);
}

/** Проверка песочницы: результат придёт событием code_probe (или его покажет GET /code/status). */
export async function probeCode(): Promise<string> {
  state.probing = true;
  const error = await attempt(() => api.codeProbe());
  if (error) state.probing = false;
  else startProbeWatch();
  return error;
}

/** Запуск и его шаги после последнего известного. */
export async function loadRun(id: string): Promise<string> {
  try {
    const got = await api.run(id, lastSeq(state.steps[id]));
    state.runs = upsertRun(state.runs, got.run).runs;
    state.steps = { ...state.steps, [id]: appendSteps(state.steps[id] ?? [], got.steps ?? []) };
    return "";
  } catch (e) {
    return message(e);
  }
}

/**
 * После переподключения: открытые запуски, и те, что закончились, отправлены или выброшены, пока связи
 * не было (в том числе ждавшие решения), плюс шаги открытого. Реестр проектов — ради свежего active_run.
 */
export async function syncRuns(): Promise<void> {
  let open: CodeRun[];
  try {
    open = await api.runs({ active: true });
  } catch {
    return;
  }
  const stale = staleRuns(state.runs, open);
  state.runs = seedRuns(state.runs, open);
  await Promise.all([
    ...[...new Set([...stale, ...(state.runSheet ? [state.runSheet] : [])])].map(loadRun),
    refreshProjects(),
  ]);
}

/** Недавние запуски всех проектов — для плашек на карточках. */
export async function refreshRuns(): Promise<void> {
  try {
    state.runs = seedRuns(state.runs, await api.runs({ limit: 30 }));
  } catch {
    /* ядро без запусков кода — плашек просто не будет */
  }
}

export async function loadProjectRuns(project: string): Promise<void> {
  try {
    state.runs = seedRuns(state.runs, await api.runs({ project }));
  } catch {
    /* список запусков — дополнение к карточке */
  }
}

export function openRun(id: string): void {
  state.runSheet = id;
  void loadRun(id);
}

/** Новый запуск: ошибка (403/409/429…) возвращается текстом для карточки проекта. */
export async function startRun(project: string, task: string, budget?: number): Promise<string> {
  try {
    const run = await api.startRun(project, task, budget);
    if (run?.id) {
      state.runs = upsertRun(state.runs, run).runs;
      openRun(run.id);
    }
    void refreshProjects();
    return "";
  } catch (e) {
    return message(e);
  }
}

export const cancelRun = (id: string) => attempt(() => api.cancelRun(id));
export const discardRun = (id: string) =>
  attempt(async () => {
    await api.discardRun(id);
    await loadRun(id);
    void refreshProjects();
  });
export const continueRun = (id: string, task: string, budget?: number) =>
  attempt(async () => {
    const run = await api.continueRun(id, task, budget);
    if (run?.id) state.runs = upsertRun(state.runs, run).runs;
  });
export const proposeRun = (id: string, mode?: ShipMode, subject?: string) =>
  attempt(async () => {
    await api.proposeRun(id, mode, subject);
    await Promise.all([loadRun(id), refreshConfirmations()]);
  });

async function refreshConfirmations(): Promise<void> {
  try {
    state.confirmations = await api.confirmations();
  } catch {
    /* придёт событием confirm */
  }
}

/** Правка закреплённых настроек проекта; устаревшие (409) — перечитываем реестр. */
export async function patchProject(id: string, fields: Record<string, unknown>, hash: string): Promise<string> {
  try {
    await api.patchProject(id, fields, hash);
    await refreshProjects();
    return "";
  } catch (e) {
    if (e instanceof ApiError && e.status === 409) {
      await refreshProjects();
      return "Настройки уже изменились на другом устройстве — обновил, проверьте и сохраните ещё раз.";
    }
    return message(e);
  }
}

/**
 * Тесты проекта без модели, в песочнице ядра: результат придёт событием code_check. Не пришёл за
 * CHECK_LIMIT — помечаем потерянным, чтобы «Тесты идут…» не висело и проверку можно было повторить.
 */
export async function checkTests(id: string): Promise<string> {
  state.checks = { ...state.checks, [id]: { ok: null, tail: "", since: Date.now() / 1000 } };
  const error = await attempt(() => api.checkTests(id));
  if (error) {
    const { [id]: _drop, ...rest } = state.checks;
    state.checks = rest;
  } else {
    setTimeout(() => (state.checks = expireChecks(state.checks, Date.now() / 1000)), CHECK_LIMIT * 1000 + 1000);
  }
  return error;
}

export async function addProject(path: string): Promise<string> {
  const error = await attempt(() => api.addProject(path));
  if (!error) await refreshProjects();
  return error;
}

export async function newSession(): Promise<void> {
  await guard(() => api.newSession());
}

export function setFast(on: boolean): void {
  state.fast = on;
  try {
    localStorage.setItem(FAST_KEY, on ? "1" : "0");
  } catch {
    /* не критично */
  }
}

/** Текст быстрой модели — тем же путём, что голос: ответ придёт фразами и вслух, сложное она передаст агенту. */
export async function askFast(text: string): Promise<void> {
  hands.busy(Date.now());
  player.unlock();
  player.stop();
  voice.cancel();
  resetVoice();
  state.voice.error = "";
  state.voice.transcript = text;
  state.voice.phase = "thinking";
  try {
    await voice.sendText(text);
  } catch (e) {
    fail("voice", e, (text) => (state.voice.error = text));
    resetVoice();
  }
}

/** Проба функции с экрана «Функции»: показываем разговор и отправляем фразу нужной модели. */
export async function tryPhrase(t: Try): Promise<void> {
  state.tab = "chat";
  await (t.via === "fast" ? askFast(t.text) : sendText(t.text));
  void refreshSchedule(); // проба могла поставить таймер
}

/** Нажали кнопку микрофона: перебиваем ответ и начинаем запись. */
export async function pttStart(): Promise<void> {
  hands.busy(Date.now());
  player.unlock();
  player.stop();
  voice.cancel();
  resetVoice();
  state.voice.error = "";
  try {
    await recorder.start();
    state.voice.phase = "recording";
  } catch (e) {
    fail("microphone", e, (text) => (state.voice.error = text));
  }
}

/** Отпустили кнопку: отправляем запись. */
export async function pttStop(): Promise<void> {
  if (!recorder.recording) return;
  const { pcm, seconds } = await recorder.stop();
  if (seconds < 0.4) {
    resetVoice();
    return;
  }
  if (seconds > 29) state.voice.error = "Запись обрезана до 29 секунд";
  state.voice.phase = "thinking";
  try {
    await voice.sendAudio(pcm.slice(0, 16000 * 29));
  } catch (e) {
    fail("voice", e, (text) => (state.voice.error = text));
    resetVoice();
  }
}

export function stopSpeaking(): void {
  player.stop();
  voice.cancel();
  resetVoice();
}
