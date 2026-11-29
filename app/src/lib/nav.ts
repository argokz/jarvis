/**
 * Разделы внизу экрана телефона: семь значков без подписей не узнать, поэтому внизу — четыре главных,
 * остальное — в «Ещё». На широком экране разделы слева, и там видны все.
 */
export const MAIN_TABS = ["chat", "home", "tasks", "scenarios"];

export function splitTabs<T extends { id: string }>(tabs: T[], narrow: boolean, main: string[] = MAIN_TABS) {
  // прятать один-два раздела за «Ещё» незачем: «Ещё» сам занимает место
  if (!narrow || tabs.length <= main.length + 1) return { shown: tabs, more: [] as T[] };
  return { shown: tabs.filter((t) => main.includes(t.id)), more: tabs.filter((t) => !main.includes(t.id)) };
}
