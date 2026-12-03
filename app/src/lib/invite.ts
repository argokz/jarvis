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

/** QR на экране телевизора: телефон владельца сканирует его и подтверждает вход. */
export function pairLink(base: string, code: string): string {
  return `${base.replace(/\/+$/, "")}/app/#pair=${encodeURIComponent(code)}`;
}

/** Код подключения устройства из QR («…#pair=ABCD-EFGH») или набранный руками; иначе пусто. */
export function pairCode(text: string): string {
  const raw = text.trim();
  const m = /[#&]pair=([A-Za-z0-9-]{8,12})(?:&|$)/.exec(raw);
  const code = (m ? m[1] : raw).toUpperCase().replace(/[\s-]/g, "");
  return /^[A-Z0-9]{8}$/.test(code) ? `${code.slice(0, 4)}-${code.slice(4)}` : "";
}

/** Что человек ввёл, вставил или отсканировал в единственное поле входа. */
export type Entry = { server: string; code: string } | { server: string; token: string };

const CODE = /^[A-Z0-9]{8}$/;
const TOKEN = /^[A-Za-z0-9._~+/=-]{20,}$/;

/**
 * Одна точка входа: ссылка-приглашение (из QR или сообщения) несёт и адрес ядра, и код; код набирают
 * руками («abcd efgh», «ABCD-EFGH»); длинная строка без пробелов — токен владельца. Иначе — null.
 */
export function parseEntry(text: string, server: string): Entry | null {
  const raw = text.trim();
  if (/^https?:\/\//i.test(raw)) {
    try {
      const url = new URL(raw);
      const code = joinCode(url.hash);
      return code ? { server: url.origin, code } : null;
    } catch {
      return null;
    }
  }
  const code = raw.toUpperCase().replace(/[\s-]/g, "");
  if (CODE.test(code)) return { server, code: `${code.slice(0, 4)}-${code.slice(4)}` };
  return TOKEN.test(raw) ? { server, token: raw } : null;
}
