/** Короткий ключ для <img>/<video> записей камер (заголовок Authorization они не умеют). Один на всех. */
import { api } from "./state";

let token = "";
let until = 0;
let pending: Promise<string> | null = null;

export async function mediaKey(): Promise<string> {
  if (token && Date.now() / 1000 < until - 60) return token;
  pending ??= api.recordingsToken().then((r) => {
    [token, until, pending] = [r.token, Date.now() / 1000 + r.ttl, null];
    return token;
  }, (e) => {
    pending = null;
    throw e;
  });
  return pending;
}
