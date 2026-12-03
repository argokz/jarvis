export interface Conn {
  server: string; // https://pc.tailnet.ts.net или http://127.0.0.1:8000
  token: string;
  /** дома: адрес ядра в домашней сети (http://192.168.…:8010), проверенный, — напрямую, без Tailscale */
  lan?: string;
}

/** Куда идут запросы: дома — в домашнюю сеть, иначе — на основной адрес. */
export function base(c: Conn): string {
  return (c.lan || c.server).replace(/\/+$/, "");
}

const KEY = "jarvis.conn";

/** Ядро из tailnet: Tailscale Serve проксирует https на 127.0.0.1:8010 ПК. Им пользуется телефон. */
export const TAILNET_SERVER = "https://hatboy-linux.tail0cf17.ts.net";

/**
 * Если приложение открыто с самого ядра (/app/), сервер — тот же адрес. Приложение на телефоне ходит
 * к ядру через tailnet: на самом телефоне ядра нет. Иначе — ядро на этом ПК.
 */
export function defaultServer(loc?: { origin: string; pathname: string }, ua?: string): string {
  loc ??= typeof location === "undefined" ? undefined : location;
  ua ??= typeof navigator === "undefined" ? "" : navigator.userAgent;
  if (loc?.pathname.startsWith("/app")) return loc.origin;
  return /Android/i.test(ua) ? TAILNET_SERVER : "http://127.0.0.1:8000";
}

export function loadConn(): Conn {
  try {
    const raw = localStorage.getItem(KEY);
    if (raw) {
      const c = JSON.parse(raw);
      if (typeof c.server === "string" && typeof c.token === "string") return c;
    }
  } catch {
    /* хранилище недоступно — работаем с настройками по умолчанию */
  }
  return { server: defaultServer(), token: "" };
}

export function saveConn(c: Conn): void {
  try {
    localStorage.setItem(KEY, JSON.stringify({ server: c.server, token: c.token })); // домашний адрес — отдельно
  } catch {
    /* не критично */
  }
}

/** Убрать сохранённое подключение: на ПК с ядром токен каждый раз даёт оболочка, хранить его в окне незачем. */
export function forgetConn(): void {
  try {
    localStorage.removeItem(KEY);
  } catch {
    /* не критично */
  }
}

/** Есть ли сохранённое вручную подключение к другому ядру: тогда выбор владельца важнее локального .env. */
export function storedElsewhere(local: Conn): boolean {
  const saved = loadConn();
  const same = (a: string, b: string) => a.replace(/\/+$/, "") === b.replace(/\/+$/, "");
  return !!saved.token && !same(saved.server, local.server);
}

export function httpUrl(c: Conn, path: string): string {
  return base(c) + path;
}

/** Чистый адрес WebSocket без токена в URL (авторизация идёт первым сообщением {type: "auth", token}). */
export function wsBareUrl(c: Conn, path: string): string {
  const u = new URL(path, base(c) + "/");
  u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
  return u.toString();
}

/** Совместимый адрес WebSocket с ?token= для внешних клиентов и тестов. */
export function wsUrl(c: Conn, path: string): string {
  const u = new URL(wsBareUrl(c, path));
  u.searchParams.set("token", c.token);
  return u.toString();
}
