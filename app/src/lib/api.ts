import { type Conn, httpUrl } from "./config";

export interface Message {
  id: number;
  ts: number;
  channel: string;
  role: "user" | "assistant";
  text: string;
  cost_usd?: number;
}
export interface JournalEvent {
  type: "journal";
  id: number;
  ts: number;
  channel: string;
  kind: string;
  name: string;
  text: string;
  cost_usd?: number;
}
export interface Confirmation {
  id: string;
  title: string;
  details: string;
  channel: string;
  created: number;
  expires: number;
  link?: { run?: string }; // к чему относится вопрос: запуск Claude Code
  approvers?: string[]; // откуда можно ответить; нет поля — откуда угодно
}
/** Таймер, напоминание или будильник из планировщика ядра. */
export interface Scheduled {
  id: number;
  kind: "timer" | "reminder" | "alarm";
  text: string;
  title: string;
  due: number;
  repeat: string;
  state: "pending" | "ringing";
}
/** Сценарий из vault: фраза или время запускают цепочку шагов. */
export interface Scenario {
  id: string;
  phrases: string[];
  schedule: string;
  enabled: boolean;
  without_name: boolean;
  steps: string[];
  error: string;
  file: string;
}
/** Фраза для пробы: fast отвечает быстрая модель (как голосу), agent — агент. */
export interface Try {
  text: string;
  via: "fast" | "agent";
  effect: string;
}
export interface Feature {
  id: string;
  title: string;
  state: "ready" | "setup" | "off" | "down";
  note: string;
  hint: string;
  tries: Try[];
}
export interface StatusReport {
  name: string;
  wake: string[];
  mics: number;
  spent_today: { usd: number; turns: number; cap?: number }; // агент и быстрая модель вместе; cap — потолок в день
  features: Feature[];
}
export interface SpeechCheck {
  ok: boolean;
  said: string;
  heard: string;
  tts_s: number | null;
  stt_s: number | null;
  error: string;
}
export interface VoiceTimings {
  count: number;
  median_ms: { stt_ms: number | null; model_ms: number | null; tts_ms: number | null; total_ms: number | null };
  warm_share: number | null;
}
export interface SpendingReport {
  days: { date: string; usd: number; turns: number }[];
  total_usd: number;
  total_turns: number;
  by_source: { fast: number; agent: number; code: number; prewarm: number };
  by_channel: Record<string, number>;
  cache: { read_tokens: number; write_tokens: number; input_tokens: number; hit_share: number | null };
}
/** Строка вкладки «Дом»: устройство или датчик из Home Assistant. */
export interface HomeItem {
  entity_id: string;
  domain: string;
  kind: string;
  name: string;
  device: string;
  area: string;
  control: boolean;
  available: boolean;
  exposed: boolean; // открыто голосовому ассистенту
  secondary: boolean; // настройка или диагностика устройства
  state: string;
  on: boolean | null;
  unit: string;
  brightness?: number;
  dimmable?: boolean;
  volume?: number;
  temperature?: number | null;
  current?: number | null;
  position?: number;
  area_id?: string;
  aliases?: string[]; // как ещё называть устройство голосом
  renamed?: boolean;
  speaks?: boolean; // колонка умеет произнести текст
  tv?: boolean; // пульт телевизора Android TV (remote.*)
  activity?: string; // какое приложение сейчас открыто на телевизоре
}
export interface HomeOverview {
  url: string;
  areas: string[];
  rooms?: { id: string; name: string }[];
  items: HomeItem[];
  integrations: { entry_id: string; domain: string; title: string; state: string; devices: number }[];
  discovered: { flow_id: string; handler: string; title: string }[];
}
export type HomeAction = "on" | "off" | "toggle" | "brightness" | "volume" | "temperature" | "position" | "play_pause";
export interface FlowField {
  name: string;
  label: string;
  kind: "text" | "password" | "number" | "boolean" | "select";
  required: boolean;
  default: unknown;
  options: { value: unknown; label: string }[];
}
/** Шаг мастера добавления устройства в Home Assistant. */
export interface FlowStep {
  flow_id: string;
  handler: string;
  type: string;
  title: string;
  text: string;
  errors: string[];
  url: string;
  fields: FlowField[];
  choices: { value: string; label: string }[];
}
/** Как отправлять готовую правку: только коммит, коммит и push, коммит, push и черновик PR. */
export type ShipMode = "commit" | "push" | "pr";
/** Закреплённые настройки запусков Claude Code: запуск берёт их, а не заметку в vault. */
export interface ProjectCode {
  pinned: true;
  pin_hash: string;
  drift: { field: string; pinned: unknown; note: unknown }[]; // заметка разошлась с закреплённым
  blocked: string[]; // почему запуск сейчас невозможен
  ship: ShipMode;
  can_push: boolean;
  visibility: string;
  active_run: string | null;
  test_cmd: string;
  build_cmd: string;
  path?: string;
  default_branch?: string;
  python?: string | null;
  deps_links?: string[];
  allow_tracked_secrets?: boolean;
}
export type Project = Record<string, unknown> & {
  id: string;
  status: string;
  _file: string;
  _open_tasks?: number;
  _code?: ProjectCode | { pinned: false }; // не подключённый к запускам проект из vault — только {pinned: false}
};
export type RunState =
  | "preparing" | "running" | "verifying" | "review" | "shipping" | "shipped"
  | "empty" | "blocked" | "failed" | "cancelling" | "cancelled" | "interrupted" | "discarded";
export interface RunFile {
  path: string;
  added: number;
  removed: number;
  status: string;
  binary: boolean; // строк не считаем: added и removed — 0
}
/** Запуск Claude Code в отдельной копии репозитория. */
export interface CodeRun {
  id: string;
  project: string;
  task: string;
  state: RunState;
  branch: string;
  base_sha: string;
  base_fallback: boolean; // fetch не удался — база взята из локальной ветки
  budget_usd: number;
  cost_usd: number | null; // точная цена из итога Claude Code; пока запуск идёт — null
  cost_estimated: boolean;
  est_usd: number | null; // оценка по ходу работы; null — модели нет в прайсе
  turns: number;
  started: number;
  finished: number | null;
  summary: string; // отчёт агента — данные, не факты ядра
  files: RunFile[];
  added: number;
  removed: number;
  skipped: (string | { path: string; reason?: string })[];
  flags: string[];
  tests: { ok: boolean | null; tail: string; ran: boolean };
  ship_mode: ShipMode;
  confirm_id: string | null;
  commit_sha: string;
  pushed: boolean;
  pr_url: string;
  error: string;
  ship_declined?: boolean;
}
export type StepKind = "say" | "read" | "search" | "edit" | "write" | "bash" | "test" | "denied" | "note";
export interface CodeStep {
  run_id: string;
  seq: number;
  ts: number;
  kind: StepKind;
  tool: string;
  title: string;
  detail: string;
  ok: boolean | null;
}
/** Проверка песочницы для текущей версии Claude Code и потолки трат. */
export interface CodeStatus {
  available: boolean;
  reason: string;
  probe: { ok: boolean; cli_version: string; ts: number; report: unknown } | null;
  daily_spent: number;
  daily_cap: number;
  default_budget: number;
  max_budget: number;
  parallel: number;
  roots?: string[];
  model?: string;
  max_turns?: number;
  wall_min?: number;
  probing?: boolean; // проба песочницы идёт прямо сейчас
}
/** Папка в ~/projects, которую можно подключить к запускам. */
export interface Candidate {
  name: string;
  path: string;
  branch: string;
  origin: string;
  slug: string;
  dirty: number;
  staged_secrets: string[];
  registered: boolean;
}
export interface ChatAttachment {
  name: string;
  mime: string;
  data: string;
}
export interface ChatReply {
  text: string;
  is_error: boolean;
  cost_usd: number | null;
}

export type AssistantMode = "normal" | "focus" | "guests" | "night";
export interface HomeReport {
  climate: { area: string; readings: string[] }[];
  active: { entity_id: string; name: string; area: string; domain: string }[];
  offline: { entity_id: string; name: string; area: string }[];
  power_w: number | null;
  text: string;
}
export interface BrowserTab {
  id: string;
  window_id?: number;
  title: string;
  url: string;
  active: boolean;
  audible: boolean;
  pinned?: boolean;
}
export interface BrowserTabsReport {
  mode: "extension" | "cdp" | "basic";
  tabs: BrowserTab[];
}
export interface BrowserTabRead {
  ok: boolean;
  mode: string;
  id: string;
  title: string;
  url: string;
  selection: string;
  text: string;
}
export interface TabSession {
  name: string;
  saved_at: number;
  tabs: { title: string; url: string }[];
}
export interface HotkeyStatus {
  supported: boolean;
  configured: boolean;
  binding: string;
}
export interface RunningApp {
  key: string;
  name: string;
  pid: number;
  procs: number;
  mem_mb: number;
  protected: boolean;
}
export interface InstalledApp {
  id: string;
  name: string;
  comment: string;
  exec_bin: string;
}
export interface SystemdUnit {
  unit: string;
  scope: "user" | "system";
  description: string;
  active: string;
  sub: string;
  enabled: boolean;
  protected: boolean;
  custom: boolean;
}
export interface TerminalSearchResult {
  kind: string;
  count: number;
  output: string;
}
export interface PcSink {
  id: string;
  name: string;
  default: boolean;
}
export interface PcTelemetry {
  enabled: boolean;
  ts?: number;
  cpu_pct?: number;
  ram_pct?: number;
  ram_used_gb?: number;
  ram_total_gb?: number;
  disk_free_gb?: number;
  temp_c?: number | null;
  mic_busy?: boolean;
  mic_apps?: string[];
  camera_busy?: boolean;
  sinks?: PcSink[];
  call?: { pause_enabled: boolean; sensors_enabled: boolean; in_call: boolean; reason: string; since: number; paused: string[] };
}
export interface ActiveTasks {
  agent_busy: boolean;
  scenarios: string[];
  code_runs: CodeRun[];
}
export interface VaultHit {
  path: string;
  title: string;
  score: number;
  snippet: string;
}
export interface VaultNoteItem {
  path: string;
  title: string;
  folder: string;
  size: number;
  mtime: number;
}
export interface VaultNote {
  path: string;
  title: string;
  content: string;
  mtime: number;
}
/** owner — владелец; resident — жилец: весь дом и сценарии; simple — крупные плитки открытого. */
export type Role = "owner" | "resident" | "simple";
export interface AccessUser {
  id: number;
  name: string;
  role: Role;
  created: number;
  last_seen: number;
}
export interface AccessList {
  users: AccessUser[];
  pending: { name: string; role: Role; expires: number }[];
  roles: Record<string, string>;
  simple_token: boolean;
}
/** Настройка, которую владелец меняет в приложении вместо .env. У ключей value нет — только set. */
export interface SettingField {
  key: string;
  title: string;
  group: string;
  kind: "text" | "number" | "bool" | "select" | "secret" | "list";
  hint: string;
  source: "app" | "env" | "default";
  options: string[];
  low: number;
  high: number;
  value?: string;
  set?: boolean;
}
export interface SettingsReport {
  fields: SettingField[];
  restart: boolean; // сохранено, но ядро ещё работает со старыми значениями
  file: string;
  changed?: string[];
}
export interface Invite {
  code: string;
  name: string;
  role: Role;
  expires: number;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

/**
 * Текст ошибки ядра для человека. detail бывает строкой, списком ошибок проверки (422 — раньше выходило
 * «[object Object]») или его нет вовсе (500 — «Internal Server Error»).
 */
export function errorText(status: number, body: string): string {
  if (status === 401) return "Неверный токен";
  let detail: unknown = body;
  try {
    detail = JSON.parse(body).detail ?? body;
  } catch {
    /* текст как есть */
  }
  const one = (d: unknown): string =>
    typeof d === "string" ? d : d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : "";
  const text = (Array.isArray(detail) ? detail.map(one).filter(Boolean).join("; ") : one(detail)).trim();
  if (status === 422) return `Ядро не приняло запрос: ${text || "неверные данные"}.`;
  if (status >= 500 && (!text || /^internal server error$/i.test(text) || text.startsWith("<"))) {
    return `Ядро не справилось с запросом (ошибка ${status}). Подробности — в журнале ядра.`;
  }
  return text || `Ошибка ${status}`;
}

/** Ошибка ответа ядра. */
async function failure(r: Response): Promise<ApiError> {
  return new ApiError(r.status, errorText(r.status, await r.text()));
}

export class Api {
  constructor(private conn: () => Conn) {}

  private async req<T>(path: string, init: RequestInit = {}): Promise<T> {
    const c = this.conn();
    let r: Response;
    try {
      r = await fetch(httpUrl(c, path), {
        ...init,
        headers: { Authorization: `Bearer ${c.token}`, "Content-Type": "application/json" },
      });
    } catch (e) {
      throw new ApiError(0, `Сервер недоступен: ${c.server}`);
    }
    if (!r.ok) throw await failure(r);
    const body = await r.text(); // 202 без тела — тоже успех
    return (body ? JSON.parse(body) : null) as T;
  }

  /** Ответ текстом, а не JSON: diff запуска. */
  private async text(path: string): Promise<string> {
    const c = this.conn();
    let r: Response;
    try {
      r = await fetch(httpUrl(c, path), { headers: { Authorization: `Bearer ${c.token}` } });
    } catch (e) {
      throw new ApiError(0, `Сервер недоступен: ${c.server}`);
    }
    if (!r.ok) throw await failure(r);
    return r.text();
  }

  /** Ошибка приложения → журнал ядра. Работает и без токена (ошибка входа тоже важна). */
  clientLog = (entry: Record<string, unknown>) => this.post<{ ok: boolean }>("/client-log", entry);

  private post<T>(path: string, body?: unknown): Promise<T> {
    return this.req<T>(path, { method: "POST", ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
  }

  codeStatus = () => this.req<CodeStatus>("/code/status");
  codeProbe = () => this.post<unknown>("/code/probe");
  candidates = () => this.req<Candidate[]>("/projects/candidates");
  addProject = (path: string, id?: string, sensitive?: boolean) => this.post<Project>("/projects", { path, id, sensitive });
  /** Правка закреплённых настроек; expected_hash — какие видел владелец (устарели — 409). */
  patchProject = (id: string, fields: Record<string, unknown>, expected_hash: string) =>
    this.req<ProjectCode>(`/projects/${encodeURIComponent(id)}/code`, {
      method: "PATCH",
      body: JSON.stringify({ ...fields, expected_hash }),
    });
  checkTests = (id: string) => this.post<unknown>(`/projects/${encodeURIComponent(id)}/check-tests`);
  /** Запуски проекта или все (active — только идущие). */
  runs = (q: { project?: string; active?: boolean; limit?: number } = {}) =>
    this.req<CodeRun[]>(
      q.project
        ? `/projects/${encodeURIComponent(q.project)}/runs?limit=${q.limit ?? 20}`
        : `/runs?active=${q.active ? 1 : 0}&limit=${q.limit ?? 30}`,
    );
  run = (id: string, after = 0) => this.req<{ run: CodeRun; steps: CodeStep[] }>(`/runs/${encodeURIComponent(id)}?after=${after}`);
  runDiff = (id: string, file?: string, stat = false) =>
    this.text(`/runs/${encodeURIComponent(id)}/diff?${new URLSearchParams({ ...(file ? { file } : {}), stat: stat ? "1" : "0" })}`);
  startRun = (project: string, task: string, budget_usd?: number) =>
    this.post<CodeRun>(`/projects/${encodeURIComponent(project)}/runs`, { task, budget_usd });
  cancelRun = (id: string) => this.post<unknown>(`/runs/${encodeURIComponent(id)}/cancel`);
  continueRun = (id: string, task: string, budget_usd?: number) =>
    this.post<CodeRun>(`/runs/${encodeURIComponent(id)}/continue`, { task, budget_usd });
  proposeRun = (id: string, mode?: ShipMode, subject?: string) =>
    this.post<{ confirm_id?: string }>(`/runs/${encodeURIComponent(id)}/propose`, { mode, subject });
  discardRun = (id: string) => this.post<unknown>(`/runs/${encodeURIComponent(id)}/discard`);

  me = () => this.req<{ role: Role; user: string; name: string }>("/me");
  mode = () => this.req<{ mode: AssistantMode; modes: AssistantMode[] }>("/mode");
  setMode = (mode: AssistantMode) => this.post<{ ok: boolean; mode: AssistantMode }>("/mode", { mode });
  access = () => this.req<AccessList>("/access");
  settings = () => this.req<SettingsReport>("/settings");
  saveSettings = (changes: Record<string, string | null>) =>
    this.req<SettingsReport>("/settings", { method: "PUT", body: JSON.stringify({ changes }) });
  restartCore = () => this.req<{ ok: boolean }>("/settings/restart", { method: "POST" });
  invite = (name: string, role: string) =>
    this.req<Invite>("/access/invite", { method: "POST", body: JSON.stringify({ name, role }) });
  revoke = (id: number) => this.req<{ ok: boolean }>(`/access/${id}`, { method: "DELETE" });
  cancelInvites = () => this.req<{ ok: boolean }>("/access/invites/cancel", { method: "POST" });
  /** Вход по коду от владельца: токен не нужен, нужен только адрес ядра. */
  redeem = (code: string) =>
    this.req<{ token: string; name: string; role: Role }>("/access/redeem", { method: "POST", body: JSON.stringify({ code }) });
  homeSay = (id: string, text: string) =>
    this.req<{ ok: boolean }>(`/home/entity/${encodeURIComponent(id)}/say`, { method: "POST", body: JSON.stringify({ text }) });
  homeRemote = (id: string, command: string, repeats = 1) =>
    this.req<{ ok: boolean }>(`/home/entity/${encodeURIComponent(id)}/remote`, {
      method: "POST",
      body: JSON.stringify({ command, repeats }),
    });
  homeApp = (id: string, app: string) =>
    this.req<{ ok: boolean; title: string }>(`/home/entity/${encodeURIComponent(id)}/app`, {
      method: "POST",
      body: JSON.stringify({ app }),
    });
  help = () => this.req<{ ok: boolean; repeated: boolean }>("/help", { method: "POST" });
  health = () => this.req<{ ok: boolean; model: string }>("/health");
  messages = (limit = 100) => this.req<Message[]>(`/messages?limit=${limit}`);
  journal = (limit = 100) => this.req<JournalEvent[]>(`/journal?limit=${limit}`);
  projects = () => this.req<Project[]>("/projects");
  confirmations = () => this.req<Confirmation[]>("/confirmations");
  resolve = (id: string, approve: boolean) =>
    this.req<{ ok: boolean }>(`/confirmations/${encodeURIComponent(id)}`, {
      method: "POST",
      body: JSON.stringify({ approve }),
    });
  schedule = () => this.req<Scheduled[]>("/schedule");
  scheduleStop = (id: number) => this.req<{ ok: boolean }>(`/schedule/${id}/stop`, { method: "POST" });
  scheduleSnooze = (id: number, minutes = 10) =>
    this.req<{ ok: boolean }>(`/schedule/${id}/snooze`, { method: "POST", body: JSON.stringify({ minutes }) });
  scheduleCancel = (id: number) => this.req<{ ok: boolean }>(`/schedule/${id}`, { method: "DELETE" });
  scenarios = () => this.req<Scenario[]>("/scenarios");
  scenarioRun = (id: string) =>
    this.req<{ ok: boolean; text: string }>(`/scenarios/${encodeURIComponent(id)}/run`, { method: "POST" });
  scenarioEnable = (id: string, enabled: boolean) =>
    this.req<Scenario>(`/scenarios/${encodeURIComponent(id)}/enabled`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    });
  chat = (text: string, attachments?: ChatAttachment[]) =>
    this.req<ChatReply>("/chat", {
      method: "POST",
      body: JSON.stringify({ text, channel: "app", ...(attachments?.length ? { attachments } : {}) }),
    });
  chatCancel = () => this.post<{ ok: boolean; cancelled: boolean }>("/chat/cancel");
  status = () => this.req<StatusReport>("/status");
  voiceTimings = (limit = 50) => this.req<VoiceTimings>(`/voice/timings?limit=${limit}`);
  spending = (days = 14) => this.req<SpendingReport>(`/stats/spending?days=${days}`);
  activeTasks = () => this.req<ActiveTasks>("/tasks/active");
  pcTelemetry = () => this.req<PcTelemetry>("/pc/telemetry");
  pcSetSink = (sink_id: string) => this.post<{ ok: boolean; text: string }>("/pc/audio-output", { sink_id });
  pcPower = (action: "lock" | "suspend") => this.post<{ ok: boolean; text: string }>("/pc/power", { action });
  pcTabs = () => this.req<BrowserTabsReport>("/pc/tabs");
  pcTabSessions = () => this.req<TabSession[]>("/pc/tabs/sessions");
  pcTabAct = (body: {
    action: "open" | "close" | "activate" | "reload" | "read" | "save_session" | "restore_session" | "delete_session";
    url?: string;
    tab_id?: string;
    query?: string;
    session?: string;
    close_saved?: boolean;
  }) => this.post<Record<string, unknown>>("/pc/tabs", body);
  pcHotkey = () => this.req<HotkeyStatus>("/pc/hotkey");
  pcSetHotkey = (binding = "<Super>j") =>
    this.post<{ ok: boolean; binding: string; command: string }>("/pc/hotkey", { binding });
  pcScreenshot = () => this.post<ChatAttachment>("/pc/screenshot");
  pcRunningApps = (q = "") => this.req<RunningApp[]>(`/pc/apps?${new URLSearchParams({ kind: "running", q })}`);
  pcInstalledApps = (q = "") => this.req<InstalledApp[]>(`/pc/apps?${new URLSearchParams({ kind: "installed", q })}`);
  pcAppAct = (action: "launch" | "close", query: string) =>
    this.post<{ ok: boolean; name: string }>("/pc/apps", { action, query });
  pcServices = (scope: "user" | "system" = "user", q = "") =>
    this.req<SystemdUnit[]>(`/pc/services?${new URLSearchParams({ scope, q })}`);
  pcServiceLogs = (unit: string, scope: "user" | "system" = "user", lines = 50) =>
    this.req<{ unit: string; logs: string }>(
      `/pc/services/${encodeURIComponent(unit)}/logs?${new URLSearchParams({ scope, lines: String(lines) })}`,
    );
  pcServiceAct = (body: {
    action: "start" | "stop" | "restart" | "enable" | "disable" | "create" | "remove";
    unit: string;
    exec_start?: string;
    workdir?: string;
    description?: string;
    autostart?: boolean;
  }) => this.post<Record<string, unknown>>("/pc/services", body);
  pcTerminalSearch = (kind: "processes" | "ports" | "text" | "files" | "logs", query = "", path = "") =>
    this.post<TerminalSearchResult>("/pc/terminal-search", { kind, query, path });
  vaultSearch = (q: string, limit = 8) =>
    this.req<VaultHit[]>(`/vault/search?${new URLSearchParams({ q, limit: String(limit) })}`);
  vaultNotes = (folder = "", limit = 80) =>
    this.req<VaultNoteItem[]>(`/vault/notes?${new URLSearchParams({ folder, limit: String(limit) })}`);
  vaultNote = (path: string) =>
    this.req<VaultNote>(`/vault/note?${new URLSearchParams({ path })}`);
  vaultSaveNote = (path: string, content: string) =>
    this.req<{ ok: boolean; path: string; title: string; mtime: number }>("/vault/note", {
      method: "PUT",
      body: JSON.stringify({ path, content }),
    });
  memoryDigest = () =>
    this.post<{ ok: boolean; file: string; turns: number; spent_usd: number; summary: string }>("/memory/digest");
  speechCheck = () => this.req<SpeechCheck>("/status/speech", { method: "POST" });
  speechPreview = async (voice = "", text = ""): Promise<Blob> => {
    const c = this.conn();
    let r: Response;
    try {
      r = await fetch(httpUrl(c, "/speech/preview"), {
        method: "POST",
        headers: { Authorization: `Bearer ${c.token}`, "Content-Type": "application/json" },
        body: JSON.stringify({ voice, text }),
      });
    } catch {
      throw new ApiError(0, `Сервер недоступен: ${c.server}`);
    }
    if (!r.ok) throw await failure(r);
    return r.blob();
  };
  home = () => this.req<HomeOverview>("/home");
  homeReport = () => this.req<HomeReport>("/home/report");
  homeBroadcast = (text: string) =>
    this.post<{ ok: boolean; speakers: string[]; count: number }>("/home/broadcast", { text });
  homeUndo = () => this.post<{ ok: boolean; entity_id: string; name: string; action: string }>("/home/undo");
  homeCaptureScene = (name: string, area = "", phrases: string[] = []) =>
    this.post<{ ok: boolean; text: string; steps_count: number }>("/home/scenes/capture", { name, area, phrases });
  homeAct = (id: string, action: HomeAction, value?: number) =>
    this.req<{ ok: boolean }>(`/home/entity/${encodeURIComponent(id)}`, {
      method: "POST",
      body: JSON.stringify({ action, value: value ?? null }),
    });
  homeExpose = (id: string, exposed: boolean) =>
    this.req<{ ok: boolean }>(`/home/entity/${encodeURIComponent(id)}/expose`, {
      method: "POST",
      body: JSON.stringify({ exposed }),
    });
  homeSettings = (id: string, patch: { name?: string; area_id?: string; new_area?: string; aliases?: string[] }) =>
    this.req<{ ok: boolean }>(`/home/entity/${encodeURIComponent(id)}/settings`, {
      method: "POST",
      body: JSON.stringify(patch),
    });
  scenarioCreate = (body: { name: string; phrases: string[]; schedule?: string; steps: unknown[]; without_name?: boolean }) =>
    this.req<{ ok: boolean; text: string }>("/scenarios", { method: "POST", body: JSON.stringify(body) });
  scenarioDelete = (id: string) =>
    this.req<{ ok: boolean }>(`/scenarios/${encodeURIComponent(id)}`, { method: "DELETE" });
  scenarioPhrases = (id: string, phrases: string[], without_name?: boolean) =>
    this.req<Scenario>(`/scenarios/${encodeURIComponent(id)}/phrases`, {
      method: "POST",
      body: JSON.stringify({ phrases, without_name }),
    });
  homeReload = (entry: string) =>
    this.req<{ ok: boolean }>(`/home/integrations/${encodeURIComponent(entry)}/reload`, { method: "POST" });
  homeFlow = (id: string) => this.req<FlowStep>(`/home/flows/${encodeURIComponent(id)}`);
  homeFlowAnswer = (id: string, data: Record<string, unknown>) =>
    this.req<FlowStep>(`/home/flows/${encodeURIComponent(id)}`, { method: "POST", body: JSON.stringify({ data }) });
  newSession = () => this.req<{ ok: boolean }>("/session/new", { method: "POST" });
}
