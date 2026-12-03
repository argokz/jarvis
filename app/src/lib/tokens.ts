/**
 * Токены оформления: один JSON — источник цветов для всего клиента (и для будущего экспорта в Dart).
 * Поддерживаются тёмная, светлая и системная темы с гарантией читаемости по WCAG AA.
 * Цвета закреплены за смыслом: свет — янтарный, холод и тепло — голубой и розовый, «в порядке» — зелёный,
 * авария — красный, ассистент и медиа — индиго.
 */
import tokens from "../tokens.json";

export { tokens };
export type ThemeMode = "dark" | "light" | "auto";
export type ResolvedTheme = "dark" | "light";

const THEME_KEY = "jarvis.theme";

export function loadTheme(): ThemeMode {
  try {
    const v = localStorage.getItem(THEME_KEY);
    return v === "light" || v === "auto" || v === "dark" ? v : "dark";
  } catch {
    return "dark";
  }
}

export function saveTheme(mode: ThemeMode): void {
  try {
    localStorage.setItem(THEME_KEY, mode);
  } catch {
    /* не критично */
  }
}

export function resolveTheme(mode: ThemeMode, prefersLight = false): ResolvedTheme {
  if (mode === "auto") return prefersLight ? "light" : "dark";
  return mode;
}

/** Имена и значения CSS-переменных: --bg, --surface, …, --radius, --motion. */
export function cssVars(
  t: { color: Record<string, string>; radius: string; motion: string } = tokens,
): Record<string, string> {
  const out: Record<string, string> = { "--radius": t.radius, "--motion": t.motion };
  for (const [name, value] of Object.entries(t.color)) out[`--${name}`] = value;
  return out;
}

export function themeVars(theme: ResolvedTheme): Record<string, string> {
  const palette = theme === "light" ? tokens.light : tokens.color;
  return cssVars({ color: palette, radius: tokens.radius, motion: tokens.motion });
}

export function applyTokens(root: { style: { setProperty(name: string, value: string): void } }): void {
  for (const [name, value] of Object.entries(cssVars())) root.style.setProperty(name, value);
}

export function applyTheme(
  root: { style: { setProperty(name: string, value: string): void }; dataset?: DOMStringMap },
  mode: ThemeMode,
  prefersLight = typeof matchMedia !== "undefined" && matchMedia("(prefers-color-scheme: light)").matches,
): ResolvedTheme {
  const resolved = resolveTheme(mode, prefersLight);
  for (const [name, value] of Object.entries(themeVars(resolved))) root.style.setProperty(name, value);
  root.style.setProperty("color-scheme", resolved);
  if (root.dataset) root.dataset.theme = resolved;
  // цвет системной панели (статус-бар телефона, вкладка браузера) — под фон темы
  if (typeof document !== "undefined") {
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", (resolved === "light" ? tokens.light : tokens.color).bg);
  }
  // Android: светлые значки часов и батареи на тёмной теме, тёмные — на светлой (мост из MainActivity)
  try {
    (globalThis as { JarvisScreen?: { setDarkBars?: (dark: boolean) => void } }).JarvisScreen?.setDarkBars?.(resolved === "dark");
  } catch {
    /* старое приложение без моста */
  }
  return resolved;
}

/** Контраст двух цветов #RRGGBB по WCAG 2: от 1 до 21. */
export function contrast(a: string, b: string): number {
  const luminance = (hex: string) => {
    const [r, g, bl] = [1, 3, 5].map((i) => {
      const c = parseInt(hex.slice(i, i + 2), 16) / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}
