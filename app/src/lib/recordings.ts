/** Записи камер: какой фрагмент играть для события и с какого места, как подписать время. */
import type { RecEvent, RecSegment } from "./api";

export const LEAD_SEC = 3; // показать чуть раньше начала движения: видно, откуда пришло

/** Фрагмент, в котором было событие, и смещение внутри него (секунды). */
export function segmentFor(segments: RecSegment[], t: number): { seg: RecSegment; offset: number } | null {
  const seg = segments.find((s) => s.start <= t && t < Math.max(s.end, s.start + 1)) ?? null;
  return seg ? { seg, offset: Math.max(0, t - seg.start - LEAD_SEC) } : null;
}

export const clock = (ts: number) =>
  new Date(ts * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });

export const span = (e: RecEvent) => `${Math.max(1, Math.round(e.end - e.start))} с`;

export function gb(bytes: number): string {
  return `${(bytes / 1024 ** 3).toFixed(bytes < 10 * 1024 ** 3 ? 1 : 0)} ГБ`;
}

/** «2026-12-01» в местном времени — для поля даты. */
export function today(d = new Date()): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** Что в событии: люди, животные, машины или просто движение (снег, тени, свет). */
export type RecKind = "people" | "animals" | "vehicles" | "motion";
const PEOPLE = /человек|человека/;
const ANIMALS = /кошка|собака|птица/;
const VEHICLES = /машина|грузовик|автобус|мотоцикл|велосипед/;

export function kindOf(e: RecEvent): RecKind {
  const text = (e.labels ?? []).join(" ");
  if (e.who?.length || PEOPLE.test(text)) return "people";
  if (ANIMALS.test(text)) return "animals";
  if (VEHICLES.test(text)) return "vehicles";
  return "motion";
}

/** События по часам, свежие сверху: [["18:00", [...]], ...]. */
export function byHour(events: RecEvent[]): [string, RecEvent[]][] {
  const groups = new Map<string, RecEvent[]>();
  for (const e of [...events].sort((a, b) => b.start - a.start)) {
    const h = new Date(e.start * 1000).getHours();
    const key = `${String(h).padStart(2, "0")}:00`;
    groups.set(key, [...(groups.get(key) ?? []), e]);
  }
  return [...groups.entries()];
}
