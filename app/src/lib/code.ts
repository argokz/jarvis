/**
 * Запуски Claude Code на стороне клиента: чистые функции без сети и Vue — их легко проверить тестами.
 * Состояние запусков приходит событиями code_run и code_step; здесь — как их сложить и как показать.
 */
import type { CodeRun, CodeStep, Confirmation, Project, ProjectCode, RunFile, RunState, ShipMode } from "./api";

export const STEP_RING = 300; // сколько шагов запуска держим в памяти — как и ядро

/** Запуск ещё работает: его можно остановить, и он занимает репозиторий. */
export const ACTIVE: ReadonlySet<RunState> = new Set(["preparing", "running", "verifying", "shipping", "cancelling"]);
export const isActive = (r: Pick<CodeRun, "state">): boolean => ACTIVE.has(r.state);

/** Запуск ещё открыт для ядра: идёт или ждёт решения. Такие ядро отдаёт в GET /runs?active=1 и в hello. */
export const OPEN: ReadonlySet<RunState> = new Set([...ACTIVE, "review"]);

/** Состояния, из которых можно «Доработать». */
export const CAN_CONTINUE: ReadonlySet<RunState> = new Set(["review", "empty", "blocked", "failed", "cancelled", "interrupted"]);

/** Положить запуск в словарь. changed — новый запуск или сменилось состояние: пора обновить реестр проектов. */
export function upsertRun(runs: Record<string, CodeRun>, run: CodeRun): { runs: Record<string, CodeRun>; changed: boolean } {
  const was = runs[run.id];
  return { runs: { ...runs, [run.id]: run }, changed: !was || was.state !== run.state };
}

/** Запуски из hello или GET /runs поверх известных. */
export function seedRuns(runs: Record<string, CodeRun>, list: CodeRun[] | undefined | null): Record<string, CodeRun> {
  const out = { ...runs };
  for (const r of list ?? []) out[r.id] = r;
  return out;
}

/**
 * После переподключения: известные клиенту открытые запуски, которых больше нет среди открытых у ядра, —
 * они закончились, отправлены или выброшены, пока связи не было. Их нужно перечитать.
 */
export function staleRuns(runs: Record<string, CodeRun>, open: CodeRun[]): string[] {
  const ids = new Set(open.map((r) => r.id));
  return Object.values(runs).filter((r) => OPEN.has(r.state) && !ids.has(r.id)).map((r) => r.id);
}

/**
 * Запуск, который сейчас занимает проект. active_run из реестра может устареть (запуск закончился,
 * пока не было связи, или ждёт решения — это новую задачу не блокирует), поэтому верим только его состоянию.
 */
export function busyRun(list: CodeRun[], all: Record<string, CodeRun>, activeId: string | null | undefined): CodeRun | undefined {
  const own = list.find(isActive);
  if (own) return own;
  const r = activeId ? all[activeId] : undefined;
  return r && isActive(r) ? r : undefined;
}

/** Закреплённые настройки проекта, если он подключён к запускам; иначе undefined. */
export const pinOf = (p: Pick<Project, "_code"> | undefined): ProjectCode | undefined => (p?._code?.pinned ? p._code : undefined);

/** Добавить шаги: без повторов по seq, по порядку, не больше STEP_RING последних. */
export function appendSteps(steps: CodeStep[], add: CodeStep[], cap = STEP_RING): CodeStep[] {
  if (!add.length) return steps;
  const seen = new Set(steps.map((s) => s.seq));
  const fresh = add.filter((s) => !seen.has(s.seq));
  if (!fresh.length) return steps;
  const all = [...steps, ...fresh].sort((a, b) => a.seq - b.seq);
  return all.length > cap ? all.slice(-cap) : all;
}

/** Номер последнего шага: после переподключения просим только то, что было после него. */
export const lastSeq = (steps: CodeStep[] | undefined): number => (steps?.length ? steps[steps.length - 1].seq : 0);

/** Запуски проекта, свежие сверху. */
export const projectRuns = (runs: Record<string, CodeRun>, project: string): CodeRun[] =>
  Object.values(runs).filter((r) => r.project === project && r.state !== "discarded").sort((a, b) => b.started - a.started);

export type Tone = "ai" | "warn" | "danger" | "ok" | "muted";

export const STATE_LABEL: Record<RunState, string> = {
  preparing: "готовлю копию",
  running: "работает",
  verifying: "проверяю тесты",
  review: "ждёт решения",
  shipping: "отправляю",
  shipped: "отправлено",
  empty: "без изменений",
  blocked: "остановлен",
  failed: "не вышло",
  cancelling: "останавливаю",
  cancelled: "остановлен вами",
  interrupted: "прерван",
  discarded: "выброшен",
};
export const stateLabel = (s: string): string => STATE_LABEL[s as RunState] ?? s;

export function stateTone(s: RunState): Tone {
  if (ACTIVE.has(s)) return "ai";
  if (s === "review") return "warn";
  if (s === "blocked" || s === "failed") return "danger";
  if (s === "shipped") return "ok";
  return "muted";
}

/** «$2» для круглых сумм, иначе с центами. */
export const money = (v: number): string => (Number.isInteger(v) ? `$${v}` : `$${v.toFixed(2)}`);

type CostPart = Pick<CodeRun, "state" | "cost_usd" | "cost_estimated" | "est_usd" | "budget_usd">;

/**
 * Сколько потрачено. Пока запуск идёт — оценка: cost_usd ещё null (или итог прошлых ходов у доработки),
 * est_usd — оценка по токенам, null — модели нет в прайсе. После итога — точная цена.
 */
export function spent(r: CostPart): { usd: number | null; approx: boolean } {
  if (isActive(r) || r.cost_usd === null || r.cost_usd === undefined) {
    if (r.est_usd !== null && r.est_usd !== undefined) return { usd: (r.cost_usd ?? 0) + r.est_usd, approx: true };
    // оценки нет: прошлые ходы доработки показываем, пустой счётчик — нет («$0.00» выглядело бы как итог)
    return { usd: r.cost_usd ? r.cost_usd : null, approx: true };
  }
  return { usd: r.cost_usd, approx: !!r.cost_estimated };
}

/** Траты запуска: «≈$0.31 из $2.00» по ходу, «≈… из» без оценки, точные после итога. */
export function costText(r: CostPart, short = false): string {
  const cap = short ? money(r.budget_usd) : `$${r.budget_usd.toFixed(2)}`;
  const s = spent(r);
  return s.usd === null ? `≈… из ${cap}` : `${s.approx ? "≈" : ""}$${s.usd.toFixed(2)} из ${cap}`;
}

/** Доля потраченного бюджета для полоски: от 0 до 1. */
export function costShare(r: CostPart): number {
  const usd = spent(r).usd ?? 0;
  return r.budget_usd > 0 ? Math.min(1, Math.max(0, usd / r.budget_usd)) : 0;
}

/** Сколько идёт запуск: «2:13», «1:02:05». */
export function elapsed(r: Pick<CodeRun, "started" | "finished">, now: number): string {
  const sec = Math.max(0, Math.round((r.finished ?? now) - r.started));
  const [h, m, s] = [Math.floor(sec / 3600), Math.floor((sec % 3600) / 60), sec % 60];
  const pad = (n: number) => String(n).padStart(2, "0");
  return h ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

export interface Chip {
  text: string;
  tone: Tone;
  pulse?: boolean;
}

/** Плашка на карточке проекта по последнему запуску. */
export function runChip(r: CodeRun | undefined, now: number): Chip | null {
  if (!r || r.state === "discarded") return null;
  if (isActive(r)) return { text: `⏳ ${stateLabel(r.state)} · ${elapsed(r, now)} · ${costText(r, true)}`, tone: "ai", pulse: true };
  switch (r.state) {
    case "review":
      return r.confirm_id ? { text: "👀 ждёт вашего «да»", tone: "warn" } : { text: "👀 ждёт решения", tone: "warn" };
    case "blocked":
      return { text: r.flags.includes("secret") ? "⛔ найден секрет" : "⛔ остановлен", tone: "danger" };
    case "shipped":
      return { text: r.pr_url ? "✅ PR" : r.pushed ? "✅ отправлено" : "✅ коммит", tone: "ok" };
    case "failed":
      return { text: "❗ не вышло", tone: "danger" };
    case "empty":
      return { text: "∅ без изменений", tone: "muted" };
    default:
      return { text: stateLabel(r.state), tone: "muted" };
  }
}

export const FLAG_TEXT: Record<string, string> = {
  secret: "Найден секрет — отправка невозможна",
  core_protected: "⚠ ядро: затронуты защищённые файлы Jarvis — подтверждение только в приложении",
  workflow: "Правка CI (.github/workflows)",
  skipped_files: "Часть файлов не попадёт в коммит",
  tests_failed: "Тесты не прошли",
  tests_not_run: "Тесты не запускались",
  base_fallback: "База локальная — fetch не удался",
};
export const flagText = (f: string): string => FLAG_TEXT[f] ?? f;

/** Пропущенный файл: строкой или {path, reason}. */
export const skippedText = (s: string | { path: string; reason?: string }): string =>
  typeof s === "string" ? s : s.reason ? `${s.path} — ${s.reason}` : s.path;

/** Тесты, которые ядро прогнало само: ✓, ✗ или «—», если не запускались. */
export function testsBadge(t: CodeRun["tests"] | undefined): { text: string; tone: Tone } {
  if (!t?.ran || t.ok === null) return { text: "тесты —", tone: "muted" };
  return t.ok ? { text: "тесты ✓", tone: "ok" } : { text: "тесты ✗", tone: "danger" };
}

/** Причина простыми словами, если ядро её не прислало. */
export function reasonText(r: Pick<CodeRun, "state" | "error">): string {
  if (r.error) return r.error;
  return ({
    failed: "Claude Code не смог закончить работу.",
    cancelled: "Запуск остановлен вами. Копия с правками сохранена.",
    interrupted: "Ядро перезапускалось во время работы. Копия с правками сохранена.",
    empty: "Claude Code ничего не изменил.",
    blocked: "В изменениях найден секрет или копия повреждена — отправлять нельзя.",
  } as Record<string, string>)[r.state] ?? "";
}

export const SHIP_LABEL: Record<ShipMode, string> = { commit: "Коммит", push: "Коммит и push", pr: "Черновик PR" };

/** Ссылка на PR открывается, только если это действительно GitHub. */
export const safeUrl = (u: string | undefined): string => (u && /^https:\/\/github\.com\//.test(u) ? u : "");

/** Числа у файла в списке изменений: двоичный файл строк не считает — «+0 −0» вводило бы в заблуждение. */
export const fileNums = (f: RunFile): string => (f.binary ? "двоичный" : `+${f.added} −${f.removed}`);

/** diff файла надо грузить: ещё не грузили или прошлая попытка не удалась (её можно повторить). */
export const needsDiff = (e: { text: string; error: string; busy: boolean } | undefined): boolean => !e || (!e.busy && !!e.error);

export type DiffKind = "add" | "del" | "hunk" | "meta" | "ctx";
/** Строки diff с разметкой для подсветки. */
export function diffLines(text: string): { kind: DiffKind; text: string }[] {
  return text.split("\n").map((line) => {
    if (/^(diff --git|index |--- |\+\+\+ |new file|deleted file|similarity|rename |Binary files)/.test(line)) return { kind: "meta", text: line };
    if (line.startsWith("@@")) return { kind: "hunk", text: line };
    if (line.startsWith("+")) return { kind: "add", text: line };
    if (line.startsWith("-")) return { kind: "del", text: line };
    return { kind: "ctx", text: line };
  });
}

/** Что владелец может поменять в закреплённом из приложения (PATCH /projects/{id}/code). */
export const PATCHABLE: ReadonlySet<string> = new Set(["test_cmd", "build_cmd", "python", "deps_links", "ship", "allow_tracked_secrets"]);

const DRIFT_HINT: Record<string, string> = {
  default_branch: "Базовая ветка закреплена при подключении, из приложения её не сменить. Запуски идут от закреплённой.",
  local_path: "Папка закреплена при подключении, из приложения её не сменить. Запуски идут в закреплённой папке.",
  repo: "Репозиторий закреплён при подключении, из приложения его не сменить. Запуски идут по закреплённому.",
  sensitive: "Пометку «реальные данные» из приложения не сменить. Запуски идут по закреплённой пометке.",
};

/** Расхождение заметки с закреплённым: можно ли «Принять» здесь, а если нет — почему. */
export function driftAction(field: string): { accept: true; hint: "" } | { accept: false; hint: string } {
  if (PATCHABLE.has(field)) return { accept: true, hint: "" };
  const why = DRIFT_HINT[field] ?? "Это поле из приложения не меняется, запуски идут по закреплённому.";
  return { accept: false, hint: `${why} Верните прежнее значение в заметке, чтобы предупреждение ушло.` };
}

/** «Проверить тесты»: ok null — идёт; lost — результат не пришёл (связь рвалась или ядро молчит слишком долго). */
export interface CheckState {
  ok: boolean | null;
  tail: string;
  since?: number; // когда нажали, секунды
  lost?: boolean;
}
export const checkPending = (c: CheckState | undefined): boolean => !!c && c.ok === null && !c.lost;

/** Ядро даёт тестам 10 минут, плюс время на копию репозитория. */
export const CHECK_LIMIT = 12 * 60;

/** Зависшие проверки: старше limit или, если all, все идущие (связь рвалась — событие могло потеряться). */
export function expireChecks(checks: Record<string, CheckState>, now: number, all = false, limit = CHECK_LIMIT): Record<string, CheckState> {
  let changed = false;
  const out: Record<string, CheckState> = {};
  for (const [id, c] of Object.entries(checks)) {
    const stuck = checkPending(c) && (all || now - (c.since ?? now) >= limit);
    out[id] = stuck ? { ...c, lost: true } : c;
    changed ||= stuck;
  }
  return changed ? out : checks;
}

export const STEP_ICON: Record<string, string> = {
  say: "💬", read: "📖", search: "🔍", edit: "✏️", write: "📝", bash: "⌨️", test: "🧪", denied: "⛔", note: "•",
};

/** Отчёт по проверке песочницы: список проверок в любом из двух видов, что присылает ядро. */
export function probeChecks(report: unknown): { name: string; ok: boolean; detail: string }[] {
  const one = (name: string, v: unknown) =>
    typeof v === "object" && v !== null
      ? { name: String((v as Record<string, unknown>).name ?? name), ok: !!(v as Record<string, unknown>).ok, detail: String((v as Record<string, unknown>).detail ?? "") }
      : { name, ok: !!v, detail: "" };
  if (Array.isArray(report)) return report.map((v, i) => one(String(i + 1), v));
  if (report && typeof report === "object") {
    const checks = (report as Record<string, unknown>).checks;
    if (checks && typeof checks === "object") return probeChecks(checks);
    return Object.entries(report as Record<string, unknown>).map(([k, v]) => one(k, v));
  }
  return [];
}

/**
 * Ответ на подтверждение: при успехе карточка уходит; если ядро не ответило — карточка остаётся,
 * а список перечитывается (вопрос мог уже закрыться в другом месте). 404, после которого вопроса нет
 * и в свежем списке, — не ошибка: его закрыл первый тап, другое устройство или Telegram.
 */
export async function settleConfirmation(
  list: Confirmation[],
  id: string,
  call: () => Promise<unknown>,
  refetch: () => Promise<Confirmation[]>,
): Promise<{ list: Confirmation[]; error: string }> {
  try {
    await call();
    return { list: list.filter((c) => c.id !== id), error: "" };
  } catch (e) {
    const error = e instanceof Error ? e.message : String(e);
    const gone = (e as { status?: unknown } | null)?.status === 404;
    try {
      const fresh = await refetch();
      return { list: fresh, error: gone && !fresh.some((c) => c.id === id) ? "" : error };
    } catch {
      return { list, error };
    }
  }
}
