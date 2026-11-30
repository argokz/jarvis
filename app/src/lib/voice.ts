/**
 * Клиент /voice/ws (протокол описан в jarvis/voice.py).
 * Сервер нумерует ходы по порядку запросов, поэтому n-й отправленный запрос = ход n:
 * всё, что пришло с другим номером, — хвост отменённого ответа, его игнорируем.
 */
export interface BargeInfo {
  text: string;
  command: string;
  stop: boolean;
}

export interface VoiceHandlers {
  transcript?(text: string, wake?: boolean): void;
  phrase?(text: string): void;
  error?(text: string): void;
  done?(info?: { followup?: boolean }): void;
  wake?(): void; // фраза без кнопки: прозвучало только имя — ядро ждёт команду
  ignored?(text: string): void; // фраза без кнопки, но к ассистенту не обращались
  barge?(info: BargeInfo): void; // голосовое перебивание по имени во время речи ассистента
  audio?(pcm: ArrayBuffer, sampleRate: number): void;
  closed?(): void;
}

interface Sock {
  readyState: number;
  binaryType: string;
  send(data: string | ArrayBufferLike | ArrayBufferView): void;
  close(): void;
  onopen: ((ev: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
  onclose: ((ev: { code: number }) => void) | null;
  onerror: ((ev: unknown) => void) | null;
}

export class VoiceClient {
  sampleRate = 48000;
  tts = false;
  stt = false;
  bargeSupported = false;
  private ws?: Sock;
  private requests = 0;
  private turn: number | null = null;
  private turnDone = true;
  private audioTurn: number | null = null;
  private ready?: Promise<void>;

  constructor(
    private url: () => string,
    private h: VoiceHandlers = {},
    private factory: (url: string) => Sock = (u) => new WebSocket(u) as unknown as Sock,
    private token?: () => string,
    private room?: () => string,
  ) {}

  get busy(): boolean {
    return this.turn !== null && !this.turnDone;
  }

  connect(): Promise<void> {
    if (this.ws && this.ws.readyState <= 1 && this.ready) return this.ready;
    this.requests = 0; // новое соединение — сервер начинает нумерацию заново
    this.turn = null;
    this.turnDone = true;
    const ws = this.factory(this.url());
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    this.ready = new Promise((resolve, reject) => {
      ws.onopen = () => {
        const tok = this.token?.();
        if (tok !== undefined) ws.send(JSON.stringify({ type: "auth", token: tok }));
      };
      ws.onmessage = (e) => {
        if (typeof e.data === "string") {
          const msg = JSON.parse(e.data);
          if (msg.type === "hello") {
            this.sampleRate = msg.sample_rate;
            this.tts = msg.tts;
            this.stt = msg.stt;
            this.bargeSupported = msg.barge === true;
            const rm = this.room?.()?.trim();
            if (rm) ws.send(JSON.stringify({ type: "room", room: rm }));
            resolve();
            return;
          }
          this.onJson(msg);
        } else {
          this.onBinary(e.data as ArrayBuffer);
        }
      };
      ws.onclose = (e) => {
        if (this.ws === ws) {
          this.ws = undefined;
          this.ready = undefined;
          if (this.busy) this.h.error?.("Соединение прервано");
          this.turnDone = true;
          this.h.closed?.();
        }
        reject(new Error(e.code === 4401 ? "Неверный токен" : "Голосовой канал недоступен"));
      };
      ws.onerror = () => {};
    });
    return this.ready;
  }

  close(): void {
    this.ws?.close();
  }

  async sendAudio(pcm: Int16Array): Promise<void> {
    await this.connect();
    this.cancel();
    this.ws!.send(pcm.buffer.slice(pcm.byteOffset, pcm.byteOffset + pcm.byteLength));
    this.waiting();
  }

  /** Фраза, пойманная без кнопки: ядро само решит, обращались ли к ассистенту по имени. */
  async sendPassive(pcm: Int16Array): Promise<void> {
    await this.connect();
    this.cancel();
    this.ws!.send(JSON.stringify({ type: "passive" }));
    this.ws!.send(pcm.buffer.slice(pcm.byteOffset, pcm.byteOffset + pcm.byteLength));
    this.waiting();
  }

  async sendText(text: string): Promise<void> {
    await this.connect();
    this.cancel();
    const rm = this.room?.()?.trim();
    this.ws!.send(JSON.stringify({ type: "text", text, ...(rm ? { room: rm } : {}) }));
    this.waiting();
  }

  /** Отправить реплику, пойманную во время речи ассистента: ядро проверит, было ли обращение по имени. */
  async sendBarge(pcm: Int16Array): Promise<void> {
    if (!this.bargeSupported || !this.ws || this.ws.readyState !== 1 || this.turn === null) return;
    this.ws.send(JSON.stringify({ type: "barge", turn: this.turn }));
    this.ws.send(pcm.buffer.slice(pcm.byteOffset, pcm.byteOffset + pcm.byteLength));
  }

  /** Обновить привязку микрофона/устройства к комнате на открытом соединении. */
  setRoom(room: string): void {
    if (this.ws?.readyState === 1) {
      this.ws.send(JSON.stringify({ type: "room", room: room.trim() }));
    }
  }

  /** Перебить текущий ответ. */
  cancel(): void {
    if (this.busy && this.ws?.readyState === 1) this.ws.send(JSON.stringify({ type: "cancel" }));
    this.turn = null;
    this.turnDone = true;
  }

  private waiting(): void {
    this.requests += 1;
    this.turn = this.requests;
    this.turnDone = false;
  }

  private onBinary(data: ArrayBuffer): void {
    if (this.audioTurn !== null && this.audioTurn === this.turn) this.h.audio?.(data, this.sampleRate);
    this.audioTurn = null;
  }

  private onJson(m: {
    type: string; turn?: number; text?: string; wake?: boolean; followup?: boolean;
    ignored?: boolean; command?: string; stop?: boolean;
  }): void {
    if (m.type === "start" || m.type === "pong") return;
    if (m.turn === undefined || m.turn !== this.turn) {
      if (m.type === "audio") this.audioTurn = null;
      return;
    }
    switch (m.type) {
      case "barge":
        if (!m.ignored) {
          this.h.barge?.({ text: m.text ?? "", command: m.command ?? "", stop: m.stop === true });
        }
        break;
      case "transcript":
        this.h.transcript?.(m.text ?? "", m.wake === true);
        break;
      case "wake":
        this.h.wake?.();
        break;
      case "ignored":
        this.h.ignored?.(m.text ?? "");
        break;
      case "text":
        this.h.phrase?.(m.text ?? "");
        break;
      case "audio":
        this.audioTurn = m.turn;
        break;
      case "error":
        this.h.error?.(m.text ?? "Ошибка");
        break;
      case "done":
        this.turnDone = true;
        this.h.done?.(m.followup === undefined ? {} : { followup: m.followup });
        break;
    }
  }
}
