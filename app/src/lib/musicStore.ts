/**
 * Музыка: общее состояние экрана «Музыка» и его частей (главная, коллекция, список, большой плеер).
 * Играет компьютер или телевизор — приложение только пульт, поэтому всё состояние берётся у ядра.
 */
import { reactive } from "vue";
import type { MusicCollection, MusicHome, MusicList, MusicRow, MusicState } from "./api";
import { api } from "./state";

export const music = reactive({
  st: null as MusicState | null,
  home: null as MusicHome | null,
  coll: null as MusicCollection | null,
  /** открытый список: плейлист, альбом, исполнитель, «Мне нравится», чарт */
  list: null as MusicList | null,
  listLoading: false,
  busy: "",
  note: "",
  player: false, // большой плеер открыт
});

const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));
let noteTimer: ReturnType<typeof setTimeout> | undefined;

export function say(text: string) {
  music.note = text;
  clearTimeout(noteTimer);
  if (text) noteTimer = setTimeout(() => (music.note = ""), 4000);
}

export async function act<T>(key: string, fn: () => Promise<T>): Promise<T | undefined> {
  music.busy = key;
  try {
    const r = await fn();
    if (r && typeof r === "object" && "state" in (r as object) && "queue" in (r as object)) music.st = r as unknown as MusicState;
    const text = (r as { text?: string } | undefined)?.text;
    if (text) say(text);
    return r;
  } catch (e) {
    say(msg(e));
  } finally {
    music.busy = "";
  }
}

export async function loadState() {
  try {
    music.st = await api.musicState();
  } catch (e) {
    say(msg(e));
  }
}

export const control = (a: string, seconds?: number) => act(a, () => api.musicControl(a, seconds));
export const playQuery = (q: string, title: string) => act(title, () => api.musicPlay({ query: q, title }));
export const playStation = (id: string, title: string) => act(id, () => api.musicPlay({ kind: "station", id, title }));
export const play = (kind: string, id: string, title: string, uid = "", start = 0) =>
  act(`${kind}:${id}:${start}`, () => api.musicPlay({ kind, id, uid, title, start }));

/** Трек из открытого списка: весь список в очередь, начиная с него — как в приложении Яндекса. */
export function playFromList(index: number) {
  const l = music.list;
  if (!l) return;
  const t = l.tracks[index];
  if (l.kind === "chart" || l.kind === "likes" || l.kind === "playlist" || l.kind === "album" || l.kind === "artist")
    return play(l.kind, l.id, l.title, l.uid, index);
  if (t) return play("track", t.id, `${t.artist} — ${t.title}`);
}

export async function openList(kind: string, id = "", uid = "") {
  music.listLoading = true;
  music.list = { kind, id, uid, title: "", subtitle: "", cover: "", tracks: [] };
  try {
    music.list = await api.musicOpen(kind, id, uid);
  } catch (e) {
    say(msg(e));
    music.list = null;
  } finally {
    music.listLoading = false;
  }
}

export async function like(t: { id?: string; ref?: string; liked: boolean }, row?: MusicRow) {
  const ref = t.ref ?? t.id ?? "";
  const r = await act("like", () => api.musicLike(ref, !t.liked));
  if (r && row) row.liked = !row.liked;
  if (r) say(t.liked ? "Убрал из «Мне нравится»" : "Добавил в «Мне нравится»");
}

export const queue = (p: Parameters<typeof api.musicQueue>[0]) => act(`q:${p.action}:${p.index ?? p.ref ?? ""}`, () => api.musicQueue(p));

export const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

/** Мелкая обложка Яндекса → крупная: …/200x200 → …/400x400 */
export const big = (url: string, size = "400x400") => url.replace(/\/\d+x\d+$/, `/${size}`);
