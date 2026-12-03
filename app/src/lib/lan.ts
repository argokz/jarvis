/**
 * Дома — напрямую: адрес ядра в домашней сети (его сообщает /me) проверяем коротким запросом /health.
 * Ответил быстро — запросы и ленты идут туда (миллисекунды), не ответил — через Tailscale, как раньше.
 */
const KEY = "jarvis.lan";
export const PROBE_MS = 450;

export function savedLan(): string {
  try {
    return localStorage.getItem(KEY) ?? "";
  } catch {
    return "";
  }
}

export function saveLan(url: string): void {
  try {
    if (url) localStorage.setItem(KEY, url);
    else localStorage.removeItem(KEY);
  } catch {
    /* не критично */
  }
}

/** Отвечает ли ядро по этому адресу быстро (дома) — true, иначе (вне дома, другая сеть) — false. */
export async function probeLan(url: string, timeout = PROBE_MS, get: typeof fetch = fetch): Promise<boolean> {
  if (!/^http:\/\/(192\.168|10)\.\d+\.\d+(:\d+)?$/.test(url.replace(/\/+$/, ""))) return false;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeout);
  try {
    const r = await get(url.replace(/\/+$/, "") + "/health", { signal: ctl.signal });
    return r.ok;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}
