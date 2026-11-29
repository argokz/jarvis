import { Framer } from "./endpoint";
import { concat, downsampleToInt16, int16ToFloat32 } from "./pcm";

/** Запись с микрофона в PCM16 моно 16 кГц — формат, который ждёт /voice/ws. */
export class Recorder {
  private ctx?: AudioContext;
  private stream?: MediaStream;
  private chunks: Float32Array[] = [];
  private startedAt = 0;

  get recording(): boolean {
    return !!this.ctx;
  }

  async start(): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error("Микрофон недоступен: нужен HTTPS или приложение (Tauri).");
    }
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    const ctx = new AudioContext();
    this.ctx = ctx;
    this.chunks = [];
    await ctx.audioWorklet.addModule(new URL("pcm-recorder.js", document.baseURI).toString());
    const src = ctx.createMediaStreamSource(this.stream);
    const node = new AudioWorkletNode(ctx, "pcm-recorder");
    node.port.onmessage = (e: MessageEvent<Float32Array>) => this.chunks.push(e.data);
    const mute = ctx.createGain();
    mute.gain.value = 0; // узел должен быть подключён к выходу, иначе браузер его не «тянет»
    src.connect(node).connect(mute).connect(ctx.destination);
    this.startedAt = performance.now();
  }

  /** Останавливает запись; возвращает PCM16 16 кГц и длительность в секундах. */
  async stop(): Promise<{ pcm: Int16Array; seconds: number }> {
    const ctx = this.ctx;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.ctx = undefined;
    if (!ctx) return { pcm: new Int16Array(0), seconds: 0 };
    const rate = ctx.sampleRate;
    await ctx.close();
    const pcm = downsampleToInt16(concat(this.chunks), rate, 16000);
    this.chunks = [];
    return { pcm, seconds: (performance.now() - this.startedAt) / 1000 };
  }
}

/** Микрофон без остановки: кадры по 20 мс PCM16 16 кГц для разговора без кнопки. */
export class MicStream {
  private ctx?: AudioContext;
  private stream?: MediaStream;

  get active(): boolean {
    return !!this.ctx;
  }

  async start(onFrame: (frame: Int16Array) => void): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error("Микрофон недоступен: нужен HTTPS или приложение (Tauri).");
    }
    // шумоподавление и автоусиление браузера: тихий микрофон ноутбука становится разборчивее
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    const ctx = new AudioContext();
    this.ctx = ctx;
    await ctx.audioWorklet.addModule(new URL("pcm-recorder.js", document.baseURI).toString());
    const src = ctx.createMediaStreamSource(this.stream);
    const node = new AudioWorkletNode(ctx, "pcm-recorder");
    const framer = new Framer(ctx.sampleRate);
    node.port.onmessage = (e: MessageEvent<Float32Array>) => {
      for (const frame of framer.push(e.data)) onFrame(frame);
    };
    const mute = ctx.createGain();
    mute.gain.value = 0;
    src.connect(node).connect(mute).connect(ctx.destination);
  }

  async stop(): Promise<void> {
    this.stream?.getTracks().forEach((t) => t.stop());
    const ctx = this.ctx;
    this.ctx = undefined;
    this.stream = undefined;
    await ctx?.close();
  }
}

/** Проигрывание ответов фразами подряд; stop() обрывает всё сразу (перебивание). */
export class Player {
  private ctx?: AudioContext;
  private next = 0;
  private sources = new Set<AudioBufferSourceNode>();
  private analyser?: AnalyserNode; // громкость звучащего ответа — по ней персонаж открывает рот
  private samples?: Float32Array;

  /** Вызывать из обработчика нажатия: браузеры разрешают звук только после жеста пользователя. */
  unlock(): void {
    this.ctx ??= new AudioContext();
    void this.ctx.resume();
  }

  get playing(): boolean {
    return this.sources.size > 0;
  }

  play(pcm: ArrayBuffer, rate: number): void {
    this.unlock();
    const ctx = this.ctx!;
    const data = int16ToFloat32(pcm);
    if (!data.length) return;
    const buf = ctx.createBuffer(1, data.length, rate);
    buf.copyToChannel(data, 0);
    const src = ctx.createBufferSource();
    src.buffer = buf;
    if (!this.analyser) {
      this.analyser = ctx.createAnalyser();
      this.analyser.fftSize = 512;
      this.analyser.connect(ctx.destination);
      this.samples = new Float32Array(this.analyser.fftSize);
    }
    src.connect(this.analyser);
    const at = Math.max(ctx.currentTime + 0.03, this.next);
    src.start(at);
    this.next = at + buf.duration;
    this.sources.add(src);
    src.onended = () => this.sources.delete(src);
  }

  /** Короткий сигнал «слушаю команду» — как у колонок, когда их позвали по имени. */
  chime(): void {
    this.unlock();
    const ctx = this.ctx!;
    const at = ctx.currentTime + 0.01;
    for (const [freq, start] of [[880, 0], [1320, 0.09]] as const) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, at + start);
      gain.gain.exponentialRampToValueAtTime(0.18, at + start + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + start + 0.12);
      osc.connect(gain).connect(ctx.destination);
      osc.start(at + start);
      osc.stop(at + start + 0.14);
    }
  }

  /** Громкость того, что звучит прямо сейчас: 0 — тишина, 1 — громко. */
  level(): number {
    if (!this.analyser || !this.samples || !this.playing) return 0;
    this.analyser.getFloatTimeDomainData(this.samples as Float32Array<ArrayBuffer>);
    return rms(this.samples);
  }

  stop(): void {
    for (const s of this.sources) {
      try {
        s.stop();
      } catch {
        /* уже остановлен */
      }
    }
    this.sources.clear();
    this.next = 0;
  }
}

/** Громкость отрезка звука для рта персонажа: среднеквадратичное, растянутое так, что обычная речь ≈ 0,5–0,9. */
export function rms(samples: ArrayLike<number>): number {
  if (!samples.length) return 0;
  let sum = 0;
  for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
  return Math.min(1, Math.sqrt(sum / samples.length) * 4);
}
