/**
 * Отступы под системные панели. CSS берёт большее из env(safe-area-inset-*) и того, что передала оболочка
 * Android (JarvisInsets): WebView до ~v136 сообщает странице только вырез камеры, без строки состояния и
 * нижней панели, — на планшете шапка уходила под часы. В браузере и на ПК моста нет — работает только env().
 */
type Bridge = { get(): string };
const SIDES = ["top", "right", "bottom", "left"] as const;

/** «24,0,16.5,0» → {top: 24, …}; мусор и отрицательное — ноль. */
export function parseInsets(raw: string): Record<(typeof SIDES)[number], number> {
  const n = raw.split(",").map(Number);
  return Object.fromEntries(SIDES.map((s, i) => [s, Number.isFinite(n[i]) && n[i] > 0 ? n[i] : 0])) as Record<(typeof SIDES)[number], number>;
}

export function watchInsets(root: HTMLElement, host: { JarvisInsets?: Bridge } & EventTarget = window as never): void {
  const bridge = host.JarvisInsets;
  if (!bridge) return;
  const apply = () => {
    const v = parseInsets(bridge.get());
    for (const s of SIDES) root.style.setProperty(`--inset-${s}`, `${v[s]}px`);
  };
  apply();
  host.addEventListener("jarvis:insets", apply);
  host.addEventListener("resize", apply);
}

