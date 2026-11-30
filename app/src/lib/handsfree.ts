/**
 * Разговор без кнопки: микрофон слушает всё время, а ассистент откликается на своё имя.
 *
 * passive   — ждём обращения: каждая фраза уходит ядру «пассивно», оно ищет в ней имя («Клод», «Джарвис»).
 * checking  — ядро распознаёт фразу; следующую придерживаем, чтобы не перебить проверку.
 * command   — прозвучало только имя: сигнал, и следующая фраза — команда (ждём её до 8 секунд).
 * answering — ассистент думает и говорит: микрофон не слушаем, чтобы он не услышал сам себя.
 * followup  — ответ доиграл: ещё 5 секунд можно продолжить без имени.
 * Конец фразы определяет Endpointer по паузе — нажимать и отпускать ничего не нужно.
 */
import { COMMAND, Endpointer, PASSIVE } from "./endpoint";

export type Mode = "off" | "passive" | "checking" | "command" | "answering" | "followup";

export interface Deps {
  sendPassive(pcm: Int16Array): void;
  sendCommand(pcm: Int16Array): void;
  sendBarge?(pcm: Int16Array): void;
  playing(): boolean;
  chime(): void;
  onMode?(mode: Mode): void;
}

export const COMMAND_WAIT_MS = 8000;
export const FOLLOWUP_MS = 5000;
const AFTER_SPEECH_MS = 400; // эхо последнего слова ассистента в комнате

export class HandsFree {
  mode: Mode = "off";
  level = 0; // громкость микрофона для индикатора, 0..1
  private ep = new Endpointer(PASSIVE);
  private bargeEp = new Endpointer(PASSIVE);
  private deadline = 0; // до какого момента ждать начала команды или продолжения
  private pending: Int16Array | null = null; // фраза, договорённая во время проверки предыдущей
  private quietSince = 0; // когда ассистент замолчал
  private followup = true;

  constructor(private deps: Deps) {}

  private set(mode: Mode, now = 0, wait = 0): void {
    this.mode = mode;
    this.deadline = wait ? now + wait : 0;
    this.ep.opts = mode === "passive" || mode === "checking" ? PASSIVE : COMMAND;
    if (mode === "answering" || mode === "off") this.ep.reset();
    this.bargeEp.reset();
    this.deps.onMode?.(mode);
  }

  start(): void {
    this.pending = null;
    this.set("passive");
  }

  stop(): void {
    this.set("off");
  }

  /** Кадр 20 мс с микрофона. */
  feed(frame: Int16Array, now: number): void {
    const { rms } = this.ep.level(frame);
    this.level = Math.min(1, rms * 8);
    if (this.mode === "off") return;
    if (this.mode === "answering") {
      if (this.deps.sendBarge && this.deps.playing()) {
        const bev = this.bargeEp.feed(frame);
        if (bev?.type === "end") this.deps.sendBarge(bev.pcm);
      }
      return;
    }
    const ev = this.ep.feed(frame);
    if (ev?.type === "start" && (this.mode === "command" || this.mode === "followup")) this.deadline = 0; // человек заговорил
    if (ev?.type !== "end") return;
    if (this.mode === "passive") {
      this.set("checking", now);
      this.deps.sendPassive(ev.pcm);
    } else if (this.mode === "checking") {
      this.pending = ev.pcm; // проверка ещё идёт — эту фразу отправим следом
    } else {
      this.set("answering", now); // command или followup: это команда без имени
      this.deps.sendCommand(ev.pcm);
    }
  }

  /** Раз в 100–200 мс: сроки ожидания и момент, когда ассистент договорил. */
  tick(now: number): void {
    if ((this.mode === "command" || this.mode === "followup") && this.deadline && now >= this.deadline && !this.ep.inPhrase) {
      this.set("passive", now);
    }
    if (this.mode === "answering" && this.quietSince) {
      if (this.deps.playing()) return;
      if (now - this.quietSince >= AFTER_SPEECH_MS) {
        this.quietSince = 0;
        if (this.followup) this.set("followup", now, FOLLOWUP_MS);
        else this.set("passive", now);
      }
    }
  }

  // --- ответы ядра на наши фразы ---
  ignored(now: number): void {
    if (this.mode !== "checking") return;
    this.set("passive", now);
    this.flush();
  }

  wake(now: number): void {
    if (this.mode !== "checking") return;
    this.pending = null;
    this.deps.chime();
    this.set("command", now, COMMAND_WAIT_MS);
  }

  /** Ядро услышало обращение с командой («Клод, который час?») — начинается ответ. */
  transcript(wake: boolean, now: number): void {
    if (this.mode === "checking" && wake) {
      this.pending = null;
      this.set("answering", now);
    }
  }

  /** Ход закончен: ждём, пока доиграет звук, затем продолжение или снова ожидание имени. */
  done(followup: boolean | undefined, now: number): void {
    if (this.mode === "checking") {
      // пассивная фраза без ответа (например, «стоп» будильнику уже обработан) — слушаем дальше
      this.set("passive", now);
      this.flush();
      return;
    }
    if (this.mode !== "answering") return;
    this.followup = followup !== false;
    this.quietSince = now;
  }

  error(now: number): void {
    if (this.mode === "off") return;
    this.pending = null;
    this.set("passive", now);
  }

  /** Человек нажал кнопку 🎙 или задал вопрос текстом: на время ответа слушать не нужно. */
  busy(now: number): void {
    if (this.mode !== "off") this.set("answering", now);
  }

  /** Ядро подтвердило перебивание по имени во время ответа. */
  barged(stop: boolean, command: string, now: number): void {
    if (this.mode === "off") return;
    this.quietSince = 0;
    this.pending = null;
    if (stop) {
      this.set("passive", now);
    } else if (!command.trim()) {
      this.deps.chime();
      this.set("command", now, COMMAND_WAIT_MS);
    } else {
      this.set("answering", now);
    }
  }

  private flush(): void {
    const next = this.pending;
    this.pending = null;
    if (next && this.mode === "passive") {
      this.set("checking");
      this.deps.sendPassive(next);
    }
  }
}
