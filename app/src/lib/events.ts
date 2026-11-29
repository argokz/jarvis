/** WebSocket с автоматическим переподключением (экспоненциальная пауза до 15 с). */
/** Столько приложение может пробыть в фоне, не переподключаясь: телефон во сне рвёт связь молча. */
export const ASLEEP_MS = 30_000;

export type Status = "connecting" | "online" | "offline";

export class Reconnecting {
  private ws?: WebSocket;
  private delay = 1000;
  private timer?: ReturnType<typeof setTimeout>;
  private stopped = true;

  constructor(
    private url: () => string,
    private onMessage: (data: unknown) => void,
    private onStatus: (s: Status) => void,
    private onDenied: () => void = () => {}, // ядро не приняло токен (в том числе доступ только что отозвали)
    private token?: () => string, // если задан — отправляется первым сообщением вместо ?token= в URL
  ) {}

  start(): void {
    this.stopped = false;
    this.open();
  }

  stop(): void {
    this.stopped = true;
    clearTimeout(this.timer);
    this.ws?.close();
    this.ws = undefined;
    this.onStatus("offline");
  }

  /**
   * Окно снова на экране. После долгого фона соединение могло умереть, а «на связи» осталось:
   * переподключаемся — ядро пришлёт hello, и приложение перечитает дом и расписание.
   */
  resumed(hiddenMs: number): boolean {
    if (this.stopped || hiddenMs < ASLEEP_MS) return false;
    this.restart();
    return true;
  }

  restart(): void {
    this.stop();
    this.delay = 1000;
    this.start();
  }

  private open(): void {
    this.onStatus("connecting");
    const ws = new WebSocket(this.url());
    this.ws = ws;
    ws.onopen = () => {
      if (this.token) {
        ws.send(JSON.stringify({ type: "auth", token: this.token() }));
      } else {
        this.delay = 1000;
        this.onStatus("online");
      }
    };
    ws.onmessage = (e) => {
      try {
        const msg = JSON.parse(e.data);
        if (this.token) {
          this.delay = 1000;
          this.onStatus("online");
        }
        this.onMessage(msg);
      } catch {
        /* не JSON — пропускаем */
      }
    };
    ws.onclose = (e) => {
      if (this.ws !== ws) return;
      this.onStatus("offline");
      if (e.code === 4401) {
        this.onDenied(); // неверный или отозванный токен — не долбимся, а выясняем, кто мы теперь
        return;
      }
      if (this.stopped) return;
      this.timer = setTimeout(() => this.open(), this.delay);
      this.delay = Math.min(this.delay * 2, 15000);
    };
  }
}
