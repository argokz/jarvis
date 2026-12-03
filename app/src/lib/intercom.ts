/**
 * Переговорное между своими устройствами: позвонить на ПК или планшет и говорить, удерживая кнопку, а в остальное
 * время слышать, что там отвечают. Своё устройство принимает звонок само — с плашкой и кнопкой «Завершить».
 * Звук — PCM16 16 кГц через ядро (/intercom/ws). Чтобы не было эха, сторона, у которой сейчас звучит голос
 * собеседника, свой микрофон не передаёт.
 */
import { MicStream } from "./audio";
import { rmsInt16 } from "./endpoint";

export interface Peer { id: string; name: string; busy: boolean }
export type CallState = { with: string; name: string; role: "caller" | "callee" } | null;

const ECHO_GUARD_MS = 500; // после звука собеседника столько ещё не передаём свой микрофон

/** Передавать ли кадр с микрофона: звонящий — пока держит кнопку; принимающий — когда не звучит собеседник. */
export function shouldSend(role: "caller" | "callee", pressed: boolean, lastHeard: number, now: number): boolean {
  if (role === "caller") return pressed;
  return now - lastHeard > ECHO_GUARD_MS;
}

/**
 * Шумовой порог передатчика: тишину и фоновое шипение (автоусиление микрофона в тихой комнате) не шлём.
 * Уровень шума подстраивается сам; голос открывает порог, и он держится ещё HANGOVER мс — концы слов не режутся.
 */
export class Gate {
  noise = 0.004;
  private openUntil = 0;
  static HANGOVER = 400;

  pass(rms: number, now: number): boolean {
    const loud = rms > Math.max(0.006, this.noise * 2.5);
    if (loud) this.openUntil = now + Gate.HANGOVER;
    else this.noise = this.noise * 0.98 + rms * 0.02; // учимся только на тишине
    return now < this.openUntil;
  }
}

/**
 * Очередь проигрывания с запасом: куски по 20 мс приходят из сети неровно. Копим LEAD секунд, дальше играем
 * непрерывно; не успели — пауза и снова запас. Куски склеиваются по ~80 мс: меньше стыков — меньше щелчков.
 */
export class Jitter {
  static LEAD = 0.15;
  static BATCH = 1280; // отсчётов при 16 кГц = 80 мс
  private pending: Int16Array[] = [];
  private size = 0;
  next = 0;

  push(chunk: Int16Array): void {
    this.pending.push(chunk);
    this.size += chunk.length;
  }

  /** Что отправить на проигрывание сейчас: склеенный кусок и момент старта; null — ещё копим. */
  take(now: number, force = false): { pcm: Int16Array; at: number } | null {
    if (!this.size || (!force && this.size < Jitter.BATCH)) return null;
    const pcm = new Int16Array(this.size);
    let o = 0;
    for (const c of this.pending) {
      pcm.set(c, o);
      o += c.length;
    }
    this.pending = [];
    this.size = 0;
    const at = this.next < now + 0.02 ? now + Jitter.LEAD : this.next; // опоздали — снова набираем запас
    this.next = at + pcm.length / 16000;
    return { pcm, at };
  }

  reset(): void {
    this.pending = [];
    this.size = 0;
    this.next = 0;
  }
}

/** Громкость разговора: 1–5 (множитель ×1…×5), по умолчанию 3 — эхо- и шумоподавление голос заметно приглушают. */
const VOLUME_KEY = "jarvis.call.volume";
export function callVolume(s: Pick<Storage, "getItem"> | null = typeof localStorage === "undefined" ? null : localStorage): number {
  try {
    const v = Number(s?.getItem(VOLUME_KEY));
    return v >= 1 && v <= 5 ? v : 3;
  } catch {
    return 3;
  }
}
export function saveCallVolume(v: number, s: Pick<Storage, "setItem"> | null = typeof localStorage === "undefined" ? null : localStorage): number {
  const clamped = Math.min(5, Math.max(1, Math.round(v)));
  try {
    s?.setItem(VOLUME_KEY, String(clamped));
  } catch {
    /* не критично */
  }
  return clamped;
}

/** Проигрыватель разговора: контекст прямо на 16 кГц (без пересчёта частоты на каждом куске) и очередь с запасом. */
class CallPlayer {
  private ctx?: AudioContext;
  private out?: GainNode; // усиление → ограничитель → динамик: громко, но без хрипа на громком голосе
  private jitter = new Jitter();
  private timer: ReturnType<typeof setInterval> | undefined;

  unlock(): void {
    if (!this.ctx) {
      try {
        this.ctx = new AudioContext({ sampleRate: 16000 });
      } catch {
        this.ctx = new AudioContext(); // не умеет 16 кГц — пусть пересчитывает сам
      }
      const limiter = this.ctx.createDynamicsCompressor();
      limiter.threshold.value = -6;
      limiter.knee.value = 4;
      limiter.ratio.value = 20;
      limiter.attack.value = 0.003;
      limiter.release.value = 0.15;
      this.out = this.ctx.createGain();
      this.out.gain.value = callVolume();
      this.out.connect(limiter).connect(this.ctx.destination);
      // хвост, который копится меньше BATCH, тоже доигрываем — раз в 100 мс
      this.timer = setInterval(() => this.flush(true), 100);
    }
    void this.ctx.resume();
  }

  play(buf: ArrayBuffer): void {
    this.unlock();
    this.jitter.push(new Int16Array(buf));
    this.flush(false);
  }

  private flush(force: boolean): void {
    const ctx = this.ctx;
    if (!ctx) return;
    const got = this.jitter.take(ctx.currentTime, force);
    if (!got) return;
    const data = new Float32Array(got.pcm.length);
    for (let i = 0; i < data.length; i++) data[i] = got.pcm[i] / 32768;
    const b = ctx.createBuffer(1, data.length, 16000);
    b.copyToChannel(data, 0);
    const src = ctx.createBufferSource();
    src.buffer = b;
    src.connect(this.out ?? ctx.destination);
    src.start(got.at);
  }

  volume(v: number): void {
    if (this.out) this.out.gain.value = v;
  }

  stop(): void {
    clearInterval(this.timer);
    this.timer = undefined;
    this.jitter.reset();
    void this.ctx?.close();
    this.ctx = undefined;
    this.out = undefined;
  }
}

type Hooks = {
  url: () => string;
  token: () => string;
  id: () => string;
  name: () => string;
  onPeers: (p: Peer[]) => void;
  onCall: (c: CallState) => void;
  onNote: (text: string) => void;
  onIncoming?: () => void; // показать окно (ПК из трея)
};

export class IntercomClient {
  private ws: WebSocket | null = null;
  private retry: ReturnType<typeof setTimeout> | undefined;
  private running = false;
  private mic = new MicStream();
  private player = new CallPlayer();
  private gate = new Gate();
  private call: CallState = null;
  private lastHeard = 0;
  pressed = false;

  constructor(private hooks: Hooks) {}

  start(): void {
    if (this.running) return;
    this.running = true;
    this.connect();
  }

  stop(): void {
    this.running = false;
    clearTimeout(this.retry);
    void this.endLocal();
    this.ws?.close();
    this.ws = null;
  }

  /** Вызывать из нажатия: браузер разрешает звук только после жеста. */
  dial(to: string): void {
    this.player.unlock();
    this.send({ type: "call", to });
  }

  hangup(): void {
    this.send({ type: "hangup" });
  }

  /** Громкость собеседника 1–5; запоминается на этом устройстве. */
  volume(v: number): number {
    const set = saveCallVolume(v);
    this.player.volume(set);
    return set;
  }

  talk(on: boolean): void {
    this.player.unlock();
    this.pressed = on;
  }

  private send(m: object): void {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(m));
  }

  private connect(): void {
    if (!this.running) return;
    const ws = new WebSocket(this.hooks.url());
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "auth", token: this.hooks.token() }));
      ws.send(JSON.stringify({ type: "hello", id: this.hooks.id(), name: this.hooks.name() }));
    };
    ws.onmessage = (e) => {
      if (typeof e.data !== "string") {
        if (this.call) {
          this.lastHeard = Date.now();
          this.player.play(e.data as ArrayBuffer);
        }
        return;
      }
      let m: { type?: string; [k: string]: unknown };
      try {
        m = JSON.parse(e.data);
      } catch {
        return;
      }
      if (m.type === "peers") this.hooks.onPeers((m.peers as Peer[]) ?? []);
      else if (m.type === "incoming") void this.begin({ with: String(m.from), name: String(m.name), role: "callee" });
      else if (m.type === "connected") void this.begin({ with: String(m.with), name: String(m.name), role: "caller" });
      else if (m.type === "ended") void this.endLocal();
      else if (m.type === "error") this.hooks.onNote(String(m.text ?? "не получилось"));
    };
    ws.onclose = (e) => {
      if (this.ws === ws) this.ws = null;
      void this.endLocal();
      if (e.code === 4401) {
        this.running = false;
        return;
      }
      if (this.running) this.retry = setTimeout(() => this.connect(), 4000);
    };
  }

  private async begin(c: NonNullable<CallState>): Promise<void> {
    this.call = c;
    this.pressed = false;
    this.gate = new Gate();
    this.hooks.onCall(c);
    if (c.role === "callee") this.hooks.onIncoming?.();
    try {
      await this.mic.start((frame) => {
        if (!this.call || this.ws?.readyState !== WebSocket.OPEN) return;
        const now = Date.now();
        // порог считаем всегда (учится на тишине), а шлём — когда можно по очереди разговора и есть голос
        const loud = this.gate.pass(rmsInt16(frame), now);
        if (loud && shouldSend(this.call.role, this.pressed, this.lastHeard, now)) this.ws.send(frame.buffer as ArrayBuffer);
      });
    } catch (e) {
      this.hooks.onNote(`микрофон не включился: ${e instanceof Error ? e.message : e}`);
    }
  }

  private async endLocal(): Promise<void> {
    if (!this.call) return;
    this.call = null;
    this.pressed = false;
    this.hooks.onCall(null);
    this.player.stop();
    await this.mic.stop();
  }
}
