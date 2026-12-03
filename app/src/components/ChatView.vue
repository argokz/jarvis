<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import type { ChatAttachment } from "../lib/api";
import { channelName, time, usd } from "../lib/format";
import { dayLabel } from "../lib/markdown";
import { askFast, cancelChat, pttStart, pttStop, sendText, setFast, setHandsFree, state, stopSpeaking } from "../lib/state";
import Character from "./Character.vue";
import Icon from "./Icon.vue";
import RichText from "./RichText.vue";

interface DraftFile extends ChatAttachment {
  size: number;
  preview: string;
}

const MAX_FILES = 4;
const MAX_BYTES = 5 * 1024 * 1024;
const MAX_OFFICE = 20 * 1024 * 1024; // Word, Excel — только на печать и в папку, модели их не показать
const OFFICE = /\.(docx?|odt|rtf|xlsx?|ods|pptx?|odp)$/i;

const draft = ref("");
const files = ref<DraftFile[]>([]);
const dropOver = ref(false);
const list = ref<HTMLElement>();
const inputEl = ref<HTMLTextAreaElement>();
const fileInput = ref<HTMLInputElement>();
const copiedId = ref<number | null>(null);
let pressedAt = 0;
let toggleMode = false;

const STARTERS = [
  { title: "Сводка проектов", text: "Какие у меня проекты и какие задачи открыты?", fast: false },
  { title: "Состояние дома", text: "Что сейчас включено дома?", fast: true },
  { title: "Погода сегодня", text: "Какая сегодня погода и нужен ли зонт?", fast: true },
  { title: "Таймер на 5 минут", text: "Поставь таймер на 5 минут", fast: true },
];

function resize() {
  const el = inputEl.value;
  if (!el) return;
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 150)}px`;
}

function readAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result || ""));
    r.onerror = () => reject(new Error("Не удалось прочитать файл"));
    r.readAsDataURL(file);
  });
}

async function addFiles(picked: FileList | File[]) {
  const arr = Array.from(picked);
  for (const f of arr) {
    if (files.value.length >= MAX_FILES) {
      state.voice.error = `Не больше ${MAX_FILES} вложений за один раз`;
      break;
    }
    const office = OFFICE.test(f.name);
    if (f.size > (office ? MAX_OFFICE : MAX_BYTES)) {
      state.voice.error = `Файл «${f.name}» больше ${office ? 20 : 5} МБ`;
      continue;
    }
    try {
      const url = await readAsDataUrl(f);
      const comma = url.indexOf(",");
      const data = comma >= 0 ? url.slice(comma + 1) : url;
      const mime = f.type || "";
      files.value.push({
        name: f.name || "image.png",
        mime,
        data,
        size: f.size,
        preview: mime.startsWith("image/") ? url : "",
      });
    } catch {
      state.voice.error = `Не удалось прочитать «${f.name}»`;
    }
  }
}

function onPick(e: Event) {
  const inp = e.target as HTMLInputElement;
  if (inp.files?.length) void addFiles(inp.files);
  inp.value = "";
}

function onPaste(e: ClipboardEvent) {
  const items = e.clipboardData?.items;
  if (!items) return;
  const imgs: File[] = [];
  for (const it of items) {
    if (it.kind === "file" && it.type.startsWith("image/")) {
      const f = it.getAsFile();
      if (f) imgs.push(f);
    }
  }
  if (imgs.length) {
    e.preventDefault();
    void addFiles(imgs);
  }
}

function onDrop(e: DragEvent) {
  dropOver.value = false;
  if (e.dataTransfer?.files?.length) void addFiles(e.dataTransfer.files);
}

function removeFile(idx: number) {
  files.value.splice(idx, 1);
}

const canSend = computed(() => (!!draft.value.trim() || files.value.length > 0) && !state.sending);

/** «Распечатать»: отправить прикреплённое с просьбой напечатать — ассистент спросит подтверждение. */
async function printFiles() {
  if (!draft.value.trim()) draft.value = files.value.length > 1 ? "Распечатай эти файлы" : "Распечатай это";
  await submit();
}

async function submit() {
  const text = draft.value.trim();
  if ((!text && !files.value.length) || state.sending) return;
  const attached = files.value.map(({ name, mime, data }) => ({ name, mime, data }));
  draft.value = "";
  files.value = [];
  if (inputEl.value) inputEl.value.style.height = "auto";
  if (attached.length) await sendText(text, attached);
  else await (state.fast ? askFast(text) : sendText(text));
}

async function runStarter(s: (typeof STARTERS)[number]) {
  if (state.sending) return;
  await (s.fast ? askFast(s.text) : sendText(s.text));
}

async function copyMsg(id: number, text: string) {
  try {
    await navigator.clipboard?.writeText(text);
    copiedId.value = id;
    setTimeout(() => {
      if (copiedId.value === id) copiedId.value = null;
    }, 1600);
  } catch {
    /* буфер недоступен */
  }
}

function showDay(idx: number): string {
  const cur = state.messages[idx];
  if (!cur) return "";
  const label = dayLabel(cur.ts);
  if (idx === 0) return label;
  return dayLabel(state.messages[idx - 1].ts) !== label ? label : "";
}

function scrollDown() {
  void nextTick(() => list.value?.scrollTo({ top: list.value.scrollHeight }));
}
watch(
  () => [state.messages.length, state.sending, state.stream.text, state.stream.tool, state.voice.phrases.length, state.voice.phase],
  scrollDown,
  { immediate: true },
);

async function down(e: PointerEvent) {
  (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
  if (state.voice.phase === "recording") {
    toggleMode = false;
    await pttStop();
    return;
  }
  if (state.voice.phase === "speaking" || state.voice.phase === "thinking") stopSpeaking();
  pressedAt = performance.now();
  await pttStart();
}
async function key(e: MouseEvent) {
  if (e.detail !== 0) return;
  if (state.voice.phase === "recording") {
    toggleMode = false;
    await pttStop();
  } else if (state.voice.phase === "speaking" || state.voice.phase === "thinking") {
    stopSpeaking();
  } else {
    toggleMode = true;
    await pttStart();
  }
}
async function up() {
  if (state.voice.phase !== "recording") return;
  if (performance.now() - pressedAt < 300) {
    toggleMode = true;
    return;
  }
  if (!toggleMode) await pttStop();
}

const micLabel: Record<string, string> = {
  idle: "Удерживайте 🎙 для голоса · 📎 скриншот, PDF или текст",
  recording: "Говорите… отпустите, чтобы отправить",
  thinking: "Распознаю и думаю…",
  speaking: "Отвечаю вслух — нажмите ■, чтобы перебить",
};
const assistantName = computed(() => state.report?.name || state.assistant || "Jarvis");
</script>

<template>
  <div
    class="chat"
    @dragover.prevent="dropOver = true"
    @dragleave.self="dropOver = false"
    @drop.prevent="onDrop"
  >
    <div v-if="dropOver" class="drop-veil" @dragleave="dropOver = false">
      <div class="drop-card">
        <Icon name="paperclip" :size="26" />
        <b>Перетащите файлы сюда</b>
        <span class="small muted">Картинки, PDF и тексты до 5 МБ, документы Word и Excel до 20 МБ — можно перетащить сюда; «🖨» распечатает</span>
      </div>
    </div>

    <div ref="list" class="messages scroll">
      <div v-if="!state.messages.length && !state.sending" class="welcome">
        <div class="hero-face"><Character mood="idle" :blink="false" /></div>
        <h3>{{ assistantName }} на связи</h3>
        <p class="muted small">Общий разговор из приложения, Telegram и голоса с памятью в Obsidian-vault.</p>
        <div class="starters">
          <button v-for="s in STARTERS" :key="s.title" type="button" class="starter card" @click="runStarter(s)">
            <span class="st-head">
              <b>{{ s.title }}</b>
              <span class="badge">{{ s.fast ? "⚡ быстро" : "🧠 агент" }}</span>
            </span>
            <span class="small muted">{{ s.text }}</span>
          </button>
        </div>
      </div>

      <template v-for="(m, idx) in state.messages" :key="m.id">
        <div v-if="showDay(idx)" class="day-sep"><span>{{ showDay(idx) }}</span></div>
        <div class="msg" :class="m.role">
          <div class="bubble">
            <RichText v-if="m.role === 'assistant'" :text="m.text" />
            <template v-else>{{ m.text }}</template>
          </div>
          <div class="meta">
            <span>{{ channelName(m.channel) }} · {{ time(m.ts) }}</span>
            <span v-if="m.cost_usd" class="cost" title="Стоимость хода">{{ usd(m.cost_usd) }}</span>
            <button
              v-if="m.role === 'assistant'" type="button" class="ghost copy-msg"
              :aria-label="copiedId === m.id ? 'Скопировано' : 'Копировать ответ'"
              @click="copyMsg(m.id, m.text)"
            >
              <Icon :name="copiedId === m.id ? 'check' : 'copy'" :size="13" />
            </button>
          </div>
        </div>
      </template>

      <div v-if="state.sending || state.stream.active" class="msg assistant live-stream">
        <div class="tool-pill">
          <Character mood="thinking" :blink="false" />
          <span class="small">{{ state.stream.tool ? `${state.stream.tool}…` : "Думаю…" }}</span>
        </div>
        <div v-if="state.stream.text" class="bubble streaming">
          <RichText :text="state.stream.text" />
        </div>
      </div>

      <div v-if="state.voice.phase !== 'idle' && (state.voice.transcript || state.voice.phrases.length)" class="live">
        <div v-if="state.voice.transcript" class="msg user">
          <div class="bubble">{{ state.voice.transcript }}</div>
        </div>
        <div v-if="state.voice.phrases.length" class="msg assistant">
          <div class="bubble"><RichText :text="state.voice.phrases.join(' ')" /></div>
        </div>
      </div>
    </div>

    <div v-if="state.voice.error" class="verr" @click="state.voice.error = ''">{{ state.voice.error }}</div>
    <div v-if="state.handsfree.error" class="verr" role="alert" @click="state.handsfree.error = ''">{{ state.handsfree.error }}</div>

    <div class="composer-wrap">
      <form class="composer-box" @submit.prevent="submit">
        <div v-if="files.length" class="att-row">
          <div v-for="(f, i) in files" :key="`${f.name}-${i}`" class="att-chip">
            <img v-if="f.preview" :src="f.preview" alt="" class="att-thumb" />
            <span v-else class="att-ext">📄</span>
            <span class="att-name">{{ f.name }}</span>
            <button type="button" class="ghost att-del" aria-label="Убрать файл" @click="removeFile(i)">
              <Icon name="close" :size="13" />
            </button>
          </div>
          <button type="button" class="small print-btn" :disabled="state.sending" title="Отправить и распечатать — ассистент спросит подтверждение" @click="printFiles">🖨 Распечатать</button>
        </div>

        <textarea
          ref="inputEl"
          v-model="draft"
          rows="1"
          :placeholder="files.length ? 'Что сделать с прикреплённым файлом…' : state.fast ? 'Быстрый вопрос (ответ вслух)…' : `Написать ${assistantName}…`"
          @input="resize"
          @paste="onPaste"
          @keydown.enter.exact.prevent="submit"
        ></textarea>

        <input
          ref="fileInput"
          type="file"
          multiple
          hidden
          accept="image/*,.pdf,.txt,.md,.csv,.json,.yaml,.yml,.toml,.log,.py,.ts,.js,.vue,.rs,.sh,.sql,.xml,.html,.doc,.docx,.odt,.rtf,.xls,.xlsx,.ods,.ppt,.pptx,.odp"
          @change="onPick"
        />

        <div class="bar">
          <div class="modes">
            <button
              type="button" class="mode-pill" title="Прикрепить картинку, PDF или текстовый файл"
              aria-label="Прикрепить файл" @click="fileInput?.click()"
            >
              <Icon name="paperclip" :size="15" />
            </button>
            <button
              type="button" class="mode-pill" :class="{ on: state.fast && !files.length }" :disabled="files.length > 0"
              :aria-pressed="state.fast && !files.length"
              :title="files.length ? 'Файлы разбирает агент' : state.fast ? 'Отвечает быстрая модель и вслух' : 'Отвечает агент; нажмите — быстрый режим'"
              @click="setFast(!state.fast)"
            >
              <Icon name="bolt" :size="15" />
              <span>Быстро</span>
            </button>
            <button
              type="button" class="mode-pill ear" :class="{ on: state.handsfree.on, [state.handsfree.mode]: true }"
              :aria-pressed="state.handsfree.on"
              :title="state.handsfree.on ? 'Слушаю без кнопки — обращайтесь по имени' : 'Слушать без кнопки: откликаться на имя'"
              @click="setHandsFree(!state.handsfree.on)"
            >
              <Icon name="ear" :size="15" />
              <span>Слушать</span>
            </button>
          </div>

          <div class="send-group">
            <button
              v-if="state.sending" type="button" class="danger stop-btn" title="Остановить ответ агента"
              @click="cancelChat"
            >
              <Icon name="stop" :size="15" />
              <span>Стоп</span>
            </button>
            <button
              v-else class="primary send-btn" type="submit" :disabled="!canSend" aria-label="Отправить"
              title="Отправить (Enter)"
            >
              <Icon name="send" :size="17" />
            </button>
            <button
              type="button" class="mic" :class="state.voice.phase"
              :aria-label="micLabel[state.voice.phase]" :title="micLabel[state.voice.phase]"
              @pointerdown.prevent="down" @pointerup="up" @pointercancel="up" @click="key" @contextmenu.prevent
            >
              <Icon :name="state.voice.phase === 'speaking' ? 'stop' : 'mic'" :size="18" />
            </button>
          </div>
        </div>
      </form>
      <div class="hint small muted">
        {{ state.voice.phase === "idle" && state.fast && !files.length ? "⚡ Быстрый режим: отвечает Haiku вслух, доли цента" : micLabel[state.voice.phase] }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.chat { position: relative; flex: 1; min-height: 0; display: flex; flex-direction: column; }
.drop-veil {
  position: absolute; inset: 10px; z-index: 15;
  display: flex; align-items: center; justify-content: center;
  border-radius: 18px;
  border: 2px dashed var(--accent);
  background: color-mix(in srgb, var(--bg) 82%, transparent);
  backdrop-filter: blur(8px);
}
.drop-card { display: flex; flex-direction: column; align-items: center; gap: 6px; color: var(--accent); pointer-events: none; }

.messages { flex: 1; padding: 14px 18px 10px; display: flex; flex-direction: column; gap: 12px; }
.welcome { margin: auto 0; padding: 20px 6px; display: flex; flex-direction: column; align-items: center; text-align: center; gap: 8px; }
.hero-face { width: 68px; height: 68px; }
.hero-face :deep(svg) { width: 68px; height: 68px; }
.welcome h3 { margin: 4px 0 0; font-size: 20px; }
.welcome p { margin: 0 0 10px; max-width: 440px; }
.starters { width: 100%; max-width: 620px; display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.starter { flex-direction: column; align-items: flex-start; text-align: left; padding: 12px 14px; gap: 5px; font-weight: 400; }
.st-head { width: 100%; display: flex; justify-content: space-between; align-items: center; gap: 8px; }

.day-sep { display: flex; justify-content: center; margin: 4px 0; }
.day-sep span {
  font-size: 11.5px; color: var(--muted); padding: 2px 10px; border-radius: 999px;
  background: color-mix(in srgb, var(--surface-2) 70%, transparent); border: 1px solid var(--line);
}

.msg { display: flex; flex-direction: column; max-width: min(86%, 680px); }
.msg.user { align-self: flex-end; align-items: flex-end; }
.msg.assistant { align-self: flex-start; align-items: flex-start; }
.bubble {
  padding: 10px 14px; border-radius: 17px; white-space: pre-wrap; overflow-wrap: anywhere;
  background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow-sm);
}
.user .bubble {
  background: var(--mine); color: var(--mine-text);
  border-color: color-mix(in srgb, white 10%, transparent); border-bottom-right-radius: 5px;
}
.assistant .bubble { border-bottom-left-radius: 5px; }
.meta { display: flex; align-items: center; gap: 6px; font-size: 11.5px; color: var(--muted); margin: 3px 4px 0; }
.cost { padding: 0 6px; border-radius: 999px; background: color-mix(in srgb, var(--surface-2) 80%, transparent); }
.copy-msg { padding: 2px 5px; min-height: 22px; border-radius: 6px; color: var(--muted); opacity: 0.65; }
.copy-msg:hover { opacity: 1; color: var(--text); }

.live-stream { gap: 6px; }
.tool-pill {
  display: inline-flex; align-items: center; gap: 8px; padding: 4px 12px 4px 6px; border-radius: 999px;
  background: color-mix(in srgb, var(--ai) 12%, var(--surface));
  border: 1px solid color-mix(in srgb, var(--ai) 32%, transparent);
}
.tool-pill :deep(svg) { width: 28px; height: 28px; }
.streaming { border-color: color-mix(in srgb, var(--ai) 35%, var(--line)); }
.live { display: flex; flex-direction: column; gap: 10px; opacity: 0.88; }
.verr {
  margin: 0 18px 6px; padding: 7px 12px; border-radius: 10px;
  background: color-mix(in srgb, var(--danger) 14%, var(--surface)); color: var(--danger); font-size: 13px; cursor: pointer;
}

.composer-wrap { padding: 4px 16px 8px; display: flex; flex-direction: column; gap: 5px; }
.composer-box {
  display: flex; flex-direction: column; gap: 7px; padding: 10px 10px 8px 14px; border-radius: 18px;
  background: var(--surface); border: 1px solid var(--line-strong); box-shadow: var(--shadow-md);
  transition: border-color var(--motion), box-shadow var(--motion);
}
.composer-box:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 18%, transparent), var(--shadow-md);
}
.att-row { display: flex; flex-wrap: wrap; gap: 6px; }
.att-chip {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 3px 5px 3px 8px; border-radius: 10px;
  background: var(--surface-2); border: 1px solid var(--line); font-size: 12.5px; max-width: 220px;
}
.att-thumb { width: 26px; height: 26px; object-fit: cover; border-radius: 6px; flex: none; }
.att-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.print-btn { min-height: 34px; border-radius: 10px; }
.att-del { padding: 3px; min-width: 22px; min-height: 22px; border-radius: 6px; color: var(--muted); }

.composer-box textarea {
  border: 0; background: transparent; padding: 2px; border-radius: 0;
  resize: none; max-height: 150px; line-height: 1.45; box-shadow: none !important;
}
.bar { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.modes, .send-group { display: flex; align-items: center; gap: 6px; }
.mode-pill {
  min-height: 34px; padding: 0 11px; border-radius: 999px; font-size: 13px;
  color: var(--muted); background: color-mix(in srgb, var(--surface-2) 65%, transparent); box-shadow: none;
}
.mode-pill.on {
  color: var(--accent); border-color: color-mix(in srgb, var(--accent) 48%, transparent);
  background: color-mix(in srgb, var(--accent) 14%, transparent);
}
.mode-pill.ear.on {
  color: var(--ok); border-color: color-mix(in srgb, var(--ok) 48%, transparent);
  background: color-mix(in srgb, var(--ok) 14%, transparent);
}
.mode-pill.ear.command, .mode-pill.ear.followup { animation: pulse-ok 1.1s infinite; }

.send-btn, .mic { width: 40px; height: 40px; min-width: 40px; padding: 0; border-radius: 12px; }
.stop-btn { min-height: 38px; padding: 0 12px; border-radius: 12px; font-size: 13px; }
.mic { touch-action: none; user-select: none; }
.mic.recording { background: var(--danger); border-color: var(--danger); color: var(--bg); animation: pulse-rec 1s infinite; }
.mic.thinking { opacity: 0.72; }
.mic.speaking { background: var(--accent); border-color: var(--accent); color: var(--accent-text); }

@keyframes pulse-rec { 50% { box-shadow: 0 0 0 6px color-mix(in srgb, var(--danger) 30%, transparent); } }
@keyframes pulse-ok { 50% { box-shadow: 0 0 0 5px color-mix(in srgb, var(--ok) 26%, transparent); } }
.hint { text-align: center; font-size: 12px; }

/* Телефон: всё в одну строку — режимы значками, а 🎙 крупная: голосом здесь пользуются чаще, чем клавиатурой */
@media (max-width: 520px) {
  .composer-wrap { padding: 4px 10px 6px; }
  .bar { flex-wrap: nowrap; }
  .mode-pill { padding: 0 10px; }
  .mode-pill span { display: none; }
  .send-btn { width: 44px; height: 44px; min-width: 44px; }
  .mic { width: 52px; height: 52px; min-width: 52px; border-radius: 16px; border-color: var(--accent); color: var(--accent); }
  .mic :deep(svg) { width: 24px; height: 24px; }
}
</style>
