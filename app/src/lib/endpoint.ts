/**
 * Где начинается и кончается фраза в непрерывном звуке с микрофона — без кнопки.
 * Энергетический детектор речи с плавающим порогом: порог = уровень шума × коэффициент, а уровень шума
 * медленно подстраивается в тишине. Фраза начинается после нескольких кадров речи (с захватом звука чуть
 * раньше, чтобы не съесть первый слог) и кончается после паузы заданной длины.
 * Кадр — 20 мс PCM16 16 кГц (320 отсчётов).
 */
export const RATE = 16000;
export const FRAME = 320; // 20 мс
export const FRAME_MS = 20;

export interface EndpointOptions {
  endSilenceMs: number; // столько тишины — и фраза закончена
  maxMs: number; // длиннее не бывает: отрезаем
  minSpeechMs: number; // короче — это щелчок или кашель, а не фраза
  startFrames: number; // кадров речи подряд, чтобы начать фразу
  prerollMs: number; // звук до начала речи, который тоже берём
  ratio: number; // во сколько раз громче шума — уже речь
  floor: number; // минимальный уровень речи (RMS, 0..1): совсем тихое не считается речью даже в тишине
}

/** Ожидание обращения: фразы короткие, пауза после них короче. Команда: ждём дольше, человек может подумать. */
export const PASSIVE: EndpointOptions = { endSilenceMs: 600, maxMs: 12000, minSpeechMs: 250, startFrames: 3, prerollMs: 300, ratio: 3, floor: 0.006 };
export const COMMAND: EndpointOptions = { ...PASSIVE, endSilenceMs: 900, maxMs: 29000 };

export type EndpointEvent = { type: "start" } | { type: "end"; pcm: Int16Array; ms: number } | { type: "drop" };

export function rmsInt16(frame: Int16Array): number {
  let sum = 0;
  for (let i = 0; i < frame.length; i++) {
    const v = frame[i] / 32768;
    sum += v * v;
  }
  return Math.sqrt(sum / Math.max(1, frame.length));
}

export class Endpointer {
  noise = 0.003; // уровень шума, подстраивается сам
  private pre: Int16Array[] = [];
  private speech: Int16Array[] = [];
  private run = 0; // кадров речи подряд до начала фразы
  private silentMs = 0;
  private voicedMs = 0;
  inPhrase = false;

  constructor(public opts: EndpointOptions = PASSIVE) {}

  level(frame: Int16Array): { rms: number; speech: boolean } {
    const rms = rmsInt16(frame);
    return { rms, speech: rms > Math.max(this.opts.floor, this.noise * this.opts.ratio) };
  }

  /** Один кадр. Возвращает событие, если фраза началась, кончилась или оказалась шумом. */
  feed(frame: Int16Array): EndpointEvent | null {
    const { rms, speech } = this.level(frame);
    if (!this.inPhrase) {
      if (!speech) this.noise = this.noise * 0.95 + rms * 0.05; // в тишине шум учится; речь его не задирает
      this.pre.push(frame);
      const keep = Math.ceil(this.opts.prerollMs / FRAME_MS) + this.opts.startFrames;
      if (this.pre.length > keep) this.pre.shift();
      this.run = speech ? this.run + 1 : 0;
      if (this.run < this.opts.startFrames) return null;
      this.inPhrase = true;
      this.speech = [...this.pre];
      this.pre = [];
      this.silentMs = 0;
      this.voicedMs = this.run * FRAME_MS;
      return { type: "start" };
    }
    this.speech.push(frame);
    if (speech) {
      this.silentMs = 0;
      this.voicedMs += FRAME_MS;
    } else {
      this.silentMs += FRAME_MS;
    }
    const ms = this.speech.length * FRAME_MS;
    if (this.silentMs < this.opts.endSilenceMs && ms < this.opts.maxMs) return null;
    return this.finish();
  }

  /** Закончить фразу сейчас (например, по таймеру ожидания команды). */
  finish(): EndpointEvent | null {
    if (!this.inPhrase) return null;
    const frames = this.speech;
    const voiced = this.voicedMs;
    this.reset();
    if (voiced < this.opts.minSpeechMs) return { type: "drop" };
    // хвост тишины модели не нужен: оставляем 200 мс
    const tail = Math.max(0, Math.floor((this.opts.endSilenceMs - 200) / FRAME_MS));
    const kept = frames.slice(0, Math.max(1, frames.length - tail));
    const pcm = new Int16Array(kept.reduce((n, f) => n + f.length, 0));
    let at = 0;
    for (const f of kept) {
      pcm.set(f, at);
      at += f.length;
    }
    return { type: "end", pcm, ms: (pcm.length / RATE) * 1000 };
  }

  reset(): void {
    this.inPhrase = false;
    this.speech = [];
    this.pre = [];
    this.run = 0;
    this.silentMs = 0;
    this.voicedMs = 0;
  }
}

/** Режет непрерывный Float32 любой частоты на кадры PCM16 16 кГц по 20 мс; остаток ждёт следующего куска. */
export class Framer {
  private rest: number[] = [];
  private pos = 0;

  constructor(private inRate: number) {}

  push(chunk: Float32Array): Int16Array[] {
    const ratio = this.inRate / RATE;
    const out: Int16Array[] = [];
    // простое прореживание с усреднением, как в pcm.ts, но потоковое
    for (let i = 0; i < chunk.length; i++) this.rest.push(chunk[i]);
    const samples: number[] = [];
    while (this.pos + ratio <= this.rest.length) {
      const start = Math.floor(this.pos);
      const end = Math.floor(this.pos + ratio);
      let sum = 0;
      for (let j = start; j < end; j++) sum += this.rest[j];
      samples.push(sum / Math.max(1, end - start));
      this.pos += ratio;
    }
    const used = Math.floor(this.pos);
    this.rest = this.rest.slice(used);
    this.pos -= used;
    this.pending.push(...samples);
    while (this.pending.length >= FRAME) {
      const frame = new Int16Array(FRAME);
      for (let i = 0; i < FRAME; i++) {
        const v = Math.max(-1, Math.min(1, this.pending[i]));
        frame[i] = v < 0 ? Math.round(v * 0x8000) : Math.round(v * 0x7fff);
      }
      this.pending = this.pending.slice(FRAME);
      out.push(frame);
    }
    return out;
  }

  private pending: number[] = [];
}
