/**
 * Музыка Jarvis на самом устройстве (телефон, планшет): ядро присылает событие music_out — играем поток
 * трека здесь же, через <audio>. Очередь и переключение треков ведёт ядро: оно же пришлёт следующий
 * трек или «стоп». Ссылка — через ядро (/music/tv/<ключ>), токен для неё не нужен: ключ одноразовый.
 */
export interface MusicOutEvent { action: "play" | "stop"; key?: string; offset?: number; title?: string }

let audio: HTMLAudioElement | null = null;
export const musicHere = { title: "", playing: false, error: "" };

function player(): HTMLAudioElement {
  if (!audio) {
    audio = new Audio();
    audio.preload = "auto";
    audio.addEventListener("playing", () => { musicHere.playing = true; musicHere.error = ""; });
    audio.addEventListener("pause", () => { musicHere.playing = false; });
    audio.addEventListener("error", () => { musicHere.playing = false; musicHere.error = "поток не открылся"; });
  }
  return audio;
}

export function streamUrl(server: string, key: string): string {
  return `${server.replace(/\/+$/, "")}/music/tv/${encodeURIComponent(key)}`;
}

export function handleMusicOut(e: MusicOutEvent, server: string): void {
  const a = player();
  if (e.action === "stop" || !e.key) {
    a.pause();
    a.removeAttribute("src");
    a.load();
    musicHere.title = "";
    return;
  }
  musicHere.title = e.title ?? "";
  a.src = streamUrl(server, e.key);
  const offset = e.offset ?? 0;
  if (offset > 1) {
    // с той же секунды, что и на других устройствах
    a.addEventListener("loadedmetadata", () => { try { a.currentTime = offset; } catch { /* поток без перемотки */ } }, { once: true });
  }
  void a.play().catch((err: unknown) => { musicHere.error = err instanceof Error ? err.message : String(err); });
}
