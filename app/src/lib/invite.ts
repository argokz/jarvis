/**
 * Приглашение ссылкой: владелец отправляет ссылку, человек открывает её на телефоне — приложение, которое
 * отдаёт само ядро (/app), подставляет адрес и код и входит само. Код живёт в части после «#»: на сервер
 * она не уходит и в журналы не попадает.
 */

const LOCAL = /^https?:\/\/(localhost|127\.\d+\.\d+\.\d+|\[::1\])(:\d+)?\/?$/i;

/** Адрес ядра, по которому его увидят с других устройств: локальный (127.0.0.1) для них бесполезен. */
export function inviteBase(server: string, saved = ""): string {
  const clean = (s: string) => s.trim().replace(/\/+$/, "");
  if (saved.trim()) return clean(saved);
  return LOCAL.test(server.trim()) ? "" : clean(server);
}

export function inviteLink(base: string, code: string): string {
  return `${base.replace(/\/+$/, "")}/app/#join=${encodeURIComponent(code)}`;
}

/** Код из ссылки-приглашения («#join=ABCD-EFGH») или пусто. */
export function joinCode(hash: string): string {
  const m = /(?:^#|&)join=([A-Za-z0-9-]{8,12})(?:&|$)/.exec(hash);
  return m ? m[1].toUpperCase() : "";
}
