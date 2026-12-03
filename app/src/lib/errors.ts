/**
 * Ошибки по-человечески и в журнал. humanize() превращает исключение браузера или ядра в понятную фразу
 * с подсказкой, что делать; report() отправляет подробности в журнал ядра (data/logs/client.jsonl), чтобы
 * сбой можно было разобрать потом. Пока связи нет, записи копятся и уходят при следующем подключении.
 */
export interface Reported {
  level: "error" | "warn" | "info";
  where: string;
  message: string;
  name?: string;
  stack?: string;
  extra?: unknown;
}

import { isTv } from "./tv";

type Env = { tauri: boolean; secure: boolean; tv?: boolean };

const TV_MIC =
  "У телевизора нет своего микрофона, а микрофон пульта отдаёт звук только системному ассистенту. " +
  "Говорите «Джарвис, …» в комнате (слушает компьютер) или с телефона — ответ и действие будут на телевизоре.";

/** Понятная фраза для ошибки. env — где работает страница: в окне приложения или в браузере, по HTTPS или нет. */
export function humanize(err: unknown, env: Env = detectEnv()): string {
  const name = (err as { name?: string })?.name ?? "";
  const raw = err instanceof Error ? err.message : typeof err === "string" ? err : String(err ?? "");
  if ((env.tv ?? safeTv()) && /^(NotAllowedError|NotFoundError|OverconstrainedError|NotReadableError|TrackStartError)$/.test(name)) {
    return TV_MIC;
  }
  switch (name) {
    case "NotAllowedError":
      return env.tauri
        ? "Нет доступа к микрофону. Перезапустите Jarvis (значок в трее → «Выйти» и откройте снова); если не помогло — проверьте, что микрофон включён в настройках системы."
        : "Браузер не дал доступ к микрофону. Разрешите его для этого сайта: значок слева от адреса → «Микрофон» → «Разрешить», и нажмите 🎙 снова.";
    case "NotFoundError":
    case "OverconstrainedError":
      return "Микрофон не найден. Подключите микрофон или выберите его в настройках звука системы.";
    case "NotReadableError":
    case "TrackStartError":
      return "Микрофон занят другой программой. Закройте её или выберите другой микрофон.";
    case "SecurityError":
      return "Микрофон в браузере работает только по HTTPS или на этом компьютере (localhost).";
    case "AbortError":
      return "Запись прервалась. Нажмите 🎙 ещё раз.";
  }
  if (!env.secure && /getUserMedia|mediaDevices/.test(raw)) {
    return "Микрофон в браузере работает только по HTTPS или на этом компьютере (localhost).";
  }
  if (/Failed to fetch|NetworkError|Load failed|ERR_CONNECTION/i.test(raw)) {
    return "Нет связи с ядром. Проверьте, что компьютер с Jarvis включён, и адрес в «Настройках».";
  }
  if (/audioWorklet|AudioContext/.test(raw)) return "Звук в этом окне не запустился. Обновите страницу или перезапустите приложение.";
  return raw || "Что-то пошло не так.";
}

export function detectEnv(): Env {
  const g = globalThis as { __TAURI__?: unknown; isSecureContext?: boolean };
  return { tauri: !!g.__TAURI__, secure: g.isSecureContext !== false };
}

/** Запись для журнала из любого исключения: имя, сообщение, стек — без лишнего. */
export function toReport(where: string, err: unknown, extra?: unknown, level: Reported["level"] = "error"): Reported {
  const e = err as { name?: string; message?: string; stack?: string };
  return {
    level,
    where,
    name: e?.name ?? typeof err,
    message: e?.message ?? String(err),
    stack: typeof e?.stack === "string" ? e.stack.slice(0, 3000) : undefined,
    extra,
  };
}

const QUEUE_KEY = "jarvis.errors";
const QUEUE_MAX = 50;
const SAME_MS = 10_000; // одинаковую ошибку чаще раза в 10 секунд не повторяем

export class ErrorLog {
  private last = new Map<string, number>();

  constructor(
    private send: (entry: Reported & Record<string, unknown>) => Promise<void>,
    private store: Pick<Storage, "getItem" | "setItem" | "removeItem"> | null = safeStorage(),
    private context: () => Record<string, unknown> = () => ({}),
    private clock: () => number = () => Date.now(),
  ) {}

  /** Записать. Ничего не бросает: журнал ошибок не должен ронять приложение. */
  async report(entry: Reported): Promise<void> {
    const key = `${entry.where}|${entry.name}|${entry.message}`;
    const now = this.clock();
    const seen = this.last.get(key);
    if (seen !== undefined && now - seen < SAME_MS) return;
    this.last.set(key, now);
    const full = { ...this.context(), ...entry };
    try {
      await this.send(full);
    } catch {
      this.queue(full);
    }
  }

  /** Отправить накопленное, пока не было связи. */
  async flush(): Promise<void> {
    const pending = this.load();
    if (!pending.length) return;
    this.store?.removeItem(QUEUE_KEY);
    for (const [i, entry] of pending.entries()) {
      try {
        await this.send(entry);
      } catch {
        for (const rest of pending.slice(i)) this.queue(rest); // связь снова пропала — вернуть в очередь
        return;
      }
    }
  }

  pending(): number {
    return this.load().length;
  }

  private load(): (Reported & Record<string, unknown>)[] {
    try {
      const value = JSON.parse(this.store?.getItem(QUEUE_KEY) ?? "[]");
      return Array.isArray(value) ? value : [];
    } catch {
      return [];
    }
  }

  private queue(entry: Reported & Record<string, unknown>): void {
    try {
      this.store?.setItem(QUEUE_KEY, JSON.stringify([...this.load(), entry].slice(-QUEUE_MAX)));
    } catch {
      /* хранилище недоступно — запись теряется, но приложение работает */
    }
  }
}

function safeStorage(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

function safeTv(): boolean {
  try {
    return isTv();
  } catch {
    return false;
  }
}
