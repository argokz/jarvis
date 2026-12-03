/**
 * Камера этого устройства для просмотра с других устройств владельца.
 * Включается только если здесь разрешено («Настройки → Камера этого устройства»). Тогда приложение держит
 * связь с ядром (/cameras/ws) и снимает кадры только пока кто-то смотрит: ядро присылает, кто именно, —
 * это видно на плашке, и просмотр можно остановить. Кадры — JPEG ~10 в секунду, через ядро.
 */
const ALLOW_KEY = "jarvis.camera.allow";
const ID_KEY = "jarvis.camera.id";
const FACING_KEY = "jarvis.camera.facing";
export const FPS = 10;
export const MAX_SIDE = 960;
const BACKLOG = 1_500_000; // байт в очереди сокета: связь не успевает — пропускаем кадры, а не копим

export type Facing = "user" | "environment";

type Store = Pick<Storage, "getItem" | "setItem">;
const store = (): Store | null => (typeof localStorage === "undefined" ? null : localStorage);

export function cameraAllowed(s: Store | null = store()): boolean {
  try {
    return s?.getItem(ALLOW_KEY) === "1";
  } catch {
    return false;
  }
}

export function saveCameraAllowed(on: boolean, s: Store | null = store()): void {
  try {
    s?.setItem(ALLOW_KEY, on ? "1" : "0");
  } catch {
    /* не критично */
  }
}

export function cameraFacing(s: Store | null = store()): Facing {
  try {
    return s?.getItem(FACING_KEY) === "user" ? "user" : "environment";
  } catch {
    return "environment";
  }
}

export function saveCameraFacing(f: Facing, s: Store | null = store()): void {
  try {
    s?.setItem(FACING_KEY, f);
  } catch {
    /* не критично */
  }
}

/** Постоянный id устройства для ядра: камера переподключилась — зрители остались на той же записи. */
export function deviceId(s: Store | null = store(), rnd: () => string = () => Math.random().toString(36).slice(2, 10)): string {
  try {
    const have = s?.getItem(ID_KEY);
    if (have && /^[a-z0-9]{4,40}$/.test(have)) return have;
    const id = rnd();
    s?.setItem(ID_KEY, id);
    return id;
  } catch {
    return rnd();
  }
}

/** Как называть это устройство в списке камер: комната, если задана, иначе тип устройства. */
export function deviceLabel(ua: string, width: number, room = "", tv = false): string {
  const kind = tv ? "Телевизор"
    : /Android|iPhone|iPad/i.test(ua) ? (width >= 600 || /iPad|Tablet/i.test(ua) ? "Планшет" : "Телефон") : "Компьютер";
  return room.trim() ? `${kind} · ${room.trim()}` : kind;
}

/** Размер кадра: длинная сторона не больше MAX_SIDE, пропорции сохраняются. */
export function frameSize(w: number, h: number, max = MAX_SIDE): [number, number] {
  const k = Math.min(1, max / Math.max(w, h, 1));
  return [Math.max(2, Math.round(w * k)), Math.max(2, Math.round(h * k))];
}

type Hooks = {
  url: () => string; // wss://…/cameras/ws
  token: () => string;
  name: () => string;
  onViewers: (names: string[]) => void;
  onError: (text: string) => void;
};

export class CameraPublisher {
  private ws: WebSocket | null = null;
  private stream: MediaStream | null = null;
  private video: HTMLVideoElement | null = null;
  private timer: ReturnType<typeof setInterval> | undefined;
  private retry: ReturnType<typeof setTimeout> | undefined;
  private running = false;
  viewers: string[] = [];

  constructor(private hooks: Hooks) {}

  start(): void {
    if (this.running) return;
    this.running = true;
    this.connect();
  }

  stop(): void {
    this.running = false;
    clearTimeout(this.retry);
    this.capture(false);
    this.ws?.close();
    this.ws = null;
    this.setViewers([]);
  }

  /** «Остановить» на плашке: ядро обрывает всех зрителей. */
  kick(): void {
    this.ws?.readyState === WebSocket.OPEN && this.ws.send(JSON.stringify({ type: "stop" }));
  }

  private setViewers(names: string[]): void {
    this.viewers = names;
    this.hooks.onViewers(names);
  }

  private connect(): void {
    if (!this.running) return;
    const ws = new WebSocket(this.hooks.url());
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "auth", token: this.hooks.token() }));
      ws.send(JSON.stringify({ type: "hello", id: deviceId(), name: this.hooks.name() }));
    };
    ws.onmessage = (e) => {
      if (typeof e.data !== "string") return;
      try {
        const msg = JSON.parse(e.data);
        if (msg.type === "viewers" && Array.isArray(msg.names)) {
          this.setViewers(msg.names.map(String));
          void this.capture(msg.names.length > 0);
        }
      } catch {
        /* чужое сообщение — пропускаем */
      }
    };
    ws.onclose = (e) => {
      if (this.ws === ws) this.ws = null;
      void this.capture(false);
      this.setViewers([]);
      if (e.code === 4401) {
        this.hooks.onError("ядро не пустило камеру: нужен вход владельца");
        this.running = false;
        return;
      }
      if (this.running) this.retry = setTimeout(() => this.connect(), 4000);
    };
  }

  private async capture(on: boolean): Promise<void> {
    if (!on) {
      clearInterval(this.timer);
      this.timer = undefined;
      this.stream?.getTracks().forEach((t) => t.stop());
      this.stream = null;
      if (this.video) this.video.srcObject = null;
      return;
    }
    if (this.stream) return;
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: cameraFacing(), width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
    } catch (e) {
      this.hooks.onError(`камера не включилась: ${e instanceof Error ? e.message : e}`);
      this.kick(); // зрителю — честный конец потока, а не вечное ожидание
      return;
    }
    if (!this.viewers.length) return void this.capture(false); // пока включали, все ушли
    const video = (this.video ??= Object.assign(document.createElement("video"), { muted: true, playsInline: true }));
    video.srcObject = this.stream;
    await video.play().catch(() => undefined);
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d");
    this.timer = setInterval(() => {
      const ws = this.ws;
      if (!ctx || !ws || ws.readyState !== WebSocket.OPEN || !video.videoWidth || ws.bufferedAmount > BACKLOG) return;
      const [w, h] = frameSize(video.videoWidth, video.videoHeight);
      if (canvas.width !== w || canvas.height !== h) Object.assign(canvas, { width: w, height: h });
      ctx.drawImage(video, 0, 0, w, h);
      canvas.toBlob((b) => b && ws.readyState === WebSocket.OPEN && ws.send(b), "image/jpeg", 0.62);
    }, 1000 / FPS);
  }
}

/** Команда «покажи камеру» пришла на все устройства: этому ли экрану её показывать. */
export function showHere(
  ev: { device?: string; channel?: string },
  me: { label: string; desktop: boolean; visible: boolean },
): boolean {
  const want = (ev.device ?? "").trim().toLowerCase();
  if (want) {
    if (/телев|^тв$|\bтв\b|tv/.test(want)) return me.label.toLowerCase().startsWith("телевизор");
    const pcWord = /компьют|пк|ноут|экран/.test(want);
    return pcWord ? me.desktop : me.label.toLowerCase().includes(want.replace(/е$/, "")); // «на планшете» → «планшет»
  }
  // голос с микрофона ПК и Telegram — на экран компьютера; из приложения — туда, где оно сейчас открыто
  if (ev.channel === "app") return me.visible;
  return me.desktop;
}
