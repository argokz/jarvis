/**
 * Персонаж ассистента: во что превращаются события разговора от ядра.
 * Ядро шлёт {"type": "voice", "state": …} по ленте событий: listening — позвали по имени и ждём команду,
 * heard — распознаём сказанное, thinking — пользователь сказал, ответ готовится, speaking — фраза ответа,
 * idle — ответ отправлен (after — сколько секунд ещё звучит звук), error, mics — сколько микрофонов слушают.
 */
export type Mood = "idle" | "listening" | "heard" | "thinking" | "speaking" | "error";

export interface Avatar {
  mood: Mood;
  user: string; // что сказал пользователь
  reply: string; // ответ, по фразам
  mics: number; // голосовые клиенты, которые постоянно слушают
  until: number; // до какого момента (мс) держать текущее настроение; 0 — без срока
  updated: number; // когда пришло последнее событие (мс)
}

export const SUBTITLES_MS = 12000; // сколько показывать последний разговор после ответа
const LISTEN_MS = 9000; // столько клиент ждёт команду после имени
const ERROR_MS = 4000;
const STUCK_MS = 60000; // «думает» дольше минуты без событий — значит, событие потерялось

export function initial(): Avatar {
  return { mood: "idle", user: "", reply: "", mics: 0, until: 0, updated: 0 };
}

export function reduce(s: Avatar, e: { state?: string; [k: string]: unknown }, now: number): Avatar {
  const text = typeof e.text === "string" ? e.text : "";
  const user = typeof e.user === "string" ? e.user : "";
  switch (e.state) {
    case "mics":
      return { ...s, mics: Number(e.mics) || 0 };
    case "listening":
      return { ...s, mood: "listening", user: "", reply: "", until: now + LISTEN_MS, updated: now };
    case "heard":
      return { ...s, mood: "heard", until: 0, updated: now };
    case "thinking":
      return { ...s, mood: "thinking", user, reply: "", until: 0, updated: now };
    case "speaking":
      return { ...s, mood: "speaking", reply: s.mood === "speaking" || s.reply ? `${s.reply} ${text}`.trim() : text, until: 0, updated: now };
    case "idle": {
      const after = Math.max(0, Number(e.after) || 0) * 1000;
      // договаривает, пока клиент доигрывает звук, потом — покой; субтитры ещё висят
      return { ...s, mood: after > 0 && s.mood === "speaking" ? "speaking" : "idle", until: now + after, updated: now };
    }
    case "error":
      return { ...s, mood: "error", reply: text || "Что-то пошло не так", until: now + ERROR_MS, updated: now };
    default:
      return s;
  }
}

/** Что показывать прямо сейчас с учётом сроков: договорил → покой, долго «думает» без событий → покой. */
export function settle(s: Avatar, now: number): Avatar {
  if (s.until && now >= s.until && s.mood !== "idle") return { ...s, mood: "idle", until: 0 };
  if ((s.mood === "thinking" || s.mood === "heard") && s.updated && now - s.updated > STUCK_MS) return { ...s, mood: "idle" };
  return s;
}

/** Показывать ли субтитры: во время разговора и ещё немного после. */
export function subtitlesVisible(s: Avatar, now: number): boolean {
  if (!s.user && !s.reply) return false;
  return s.mood !== "idle" || now - Math.max(s.updated, s.until) < SUBTITLES_MS;
}

const CAPTION: Record<Mood, string> = {
  idle: "",
  listening: "Слушаю…",
  heard: "Разбираю…",
  thinking: "Думаю…",
  speaking: "",
  error: "",
};
export const caption = (m: Mood): string => CAPTION[m];

/** Как часто моргать и куда смотреть — детерминированно по времени, без случайных чисел в тестах. */
export function blinkAt(now: number): boolean {
  const t = now % 4700;
  return t < 140 || (now % 14100 > 13900);
}

/**
 * Через сколько обновить окно персонажа: 0 — со следующим кадром экрана (звучит свой ответ, рот следует
 * за громкостью), иначе раз в 100 мс — этого хватает на моргание (140 мс) и смену состояний; дыхание,
 * волны и точки анимирует CSS. Раньше окно перерисовывалось 60 раз в секунду и в тишине.
 */
export function frameDelay(playing: boolean): number {
  return playing ? 0 : 100;
}
