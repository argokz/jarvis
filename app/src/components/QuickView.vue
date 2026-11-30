<script setup lang="ts">
/**
 * Быстрое окно из трея или по горячей клавише (Super+J): голос, захват экрана, буфер обмена,
 * выжимка открытой вкладки, сводка дома и сценарии. Сделал дело — Esc, и окно исчезло.
 */
import { computed, onMounted, ref } from "vue";
import type { HotkeyStatus } from "../lib/api";
import { desktop } from "../lib/desktop";
import {
  api, askFast, pttStart, pttStop, refreshHome, refreshScenarios, sendText, state, stopSpeaking,
} from "../lib/state";
import HomeSummary from "./HomeSummary.vue";
import NowView from "./NowView.vue";
import RichText from "./RichText.vue";

const draft = ref("");
const field = ref<HTMLInputElement>();
const useAgent = ref(false);
const quickBusy = ref("");
const quickErr = ref("");
const agentReply = ref("");
const hotkey = ref<HotkeyStatus | null>(null);

const assistant = computed(() => state.report?.name || state.assistant || "Джарвис");
const fastAnswer = computed(() => state.voice.phrases.join(" "));
const liveText = computed(() => (state.stream.active ? state.stream.text : agentReply.value));
const isRecording = computed(() => state.voice.phase === "recording");

onMounted(async () => {
  void refreshHome();
  void refreshScenarios();
  field.value?.focus();
  if (state.role === "owner") {
    try {
      hotkey.value = await api.pcHotkey();
    } catch {
      /* не критично */
    }
  }
});

async function ask() {
  const text = draft.value.trim();
  if (!text) return;
  draft.value = "";
  quickErr.value = "";
  if (useAgent.value) {
    agentReply.value = "";
    const r = await api.chat(text).catch((e) => {
      quickErr.value = e instanceof Error ? e.message : String(e);
      return null;
    });
    if (r) agentReply.value = r.text;
  } else {
    agentReply.value = "";
    void askFast(text);
  }
}

async function toggleMic() {
  quickErr.value = "";
  if (state.voice.phase === "speaking") {
    stopSpeaking();
    return;
  }
  if (isRecording.value) {
    await pttStop();
  } else {
    agentReply.value = "";
    await pttStart();
  }
}

async function askAboutScreen() {
  quickErr.value = "";
  quickBusy.value = "Делаю снимок экрана…";
  useAgent.value = true;
  agentReply.value = "";
  try {
    const shot = await api.pcScreenshot();
    const prompt = draft.value.trim() || "Что сейчас у меня на экране? Кратко объясни главное или ошибку.";
    draft.value = "";
    quickBusy.value = "Анализирую экран…";
    await sendText(prompt, [shot]);
    const last = [...state.messages].reverse().find((m) => m.role === "assistant");
    if (last) agentReply.value = last.text;
  } catch (e) {
    quickErr.value = e instanceof Error ? e.message : String(e);
  } finally {
    quickBusy.value = "";
  }
}

async function askClipboard() {
  quickErr.value = "";
  try {
    const clip = (await navigator.clipboard.readText()).trim();
    if (!clip) {
      quickErr.value = "Буфер обмена пуст.";
      return;
    }
    const instruction = draft.value.trim() || "Кратко объясни, переведи или исправь этот текст:";
    draft.value = "";
    useAgent.value = true;
    quickBusy.value = "Разбираю буфер обмена…";
    agentReply.value = "";
    const r = await api.chat(`${instruction}\n\n\`\`\`\n${clip.slice(0, 6000)}\n\`\`\``);
    agentReply.value = r.text;
  } catch (e) {
    quickErr.value = e instanceof Error ? e.message : "Нет доступа к буферу обмена.";
  } finally {
    quickBusy.value = "";
  }
}

async function summarizeActiveTab() {
  quickErr.value = "";
  quickBusy.value = "Читаю открытую вкладку…";
  useAgent.value = true;
  agentReply.value = "";
  try {
    const page = await api.pcTabAct({ action: "read" });
    const title = String(page.title || "");
    const url = String(page.url || "");
    const body = String(page.selection || page.text || "").slice(0, 8000);
    if (!body) {
      quickErr.value = "На открытой вкладке нет читаемого текста.";
      return;
    }
    const custom = draft.value.trim() || "Сделай краткую структурированную выжимку этой страницы (до 5 пунктов):";
    draft.value = "";
    quickBusy.value = "Готовлю выжимку…";
    const r = await api.chat(`${custom}\nЗаголовок: ${title}\nURL: ${url}\n\n${body}`);
    agentReply.value = r.text;
  } catch (e) {
    quickErr.value = e instanceof Error ? e.message : String(e);
  } finally {
    quickBusy.value = "";
  }
}

async function bindHotkey() {
  quickErr.value = "";
  try {
    const res = await api.pcSetHotkey("<Super>j");
    hotkey.value = { supported: true, configured: true, binding: res.binding };
  } catch (e) {
    quickErr.value = e instanceof Error ? e.message : String(e);
  }
}
</script>

<template>
  <div class="quick" @keydown.esc="desktop.hideQuick()">
    <header>
      <strong>{{ assistant }}</strong>
      <span class="status" :class="state.status"><i></i></span>
      <button
        v-if="hotkey?.supported && !hotkey.configured"
        type="button"
        class="small ghost"
        title="Назначить глобальную клавишу Super+J в GNOME"
        @click="bindHotkey"
      >
        ⌨️ Вкл Super+J
      </button>
      <span v-else-if="hotkey?.configured" class="hk small muted" title="Глобальная клавиша быстрого окна">
        {{ hotkey.binding.replace("<Super>", "Super+") }}
      </span>
      <button type="button" class="small" @click="desktop.openMain()">Открыть всё</button>
      <button type="button" class="small" aria-label="Закрыть" @click="desktop.hideQuick()">✕</button>
    </header>

    <div class="toolbar">
      <div class="seg small">
        <button type="button" :class="{ on: !useAgent }" @click="useAgent = false">⚡ Быстро</button>
        <button type="button" :class="{ on: useAgent }" @click="useAgent = true">🧠 Агент</button>
      </div>
      <div class="actions">
        <button
          type="button"
          class="small chip"
          :disabled="!!quickBusy || state.sending"
          title="Сделать снимок экрана и спросить про него"
          @click="askAboutScreen"
        >
          📸 Экран
        </button>
        <button
          type="button"
          class="small chip"
          :disabled="!!quickBusy || state.sending"
          title="Объяснить или перевести текст из буфера обмена"
          @click="askClipboard"
        >
          📋 Буфер
        </button>
        <button
          type="button"
          class="small chip"
          :disabled="!!quickBusy || state.sending"
          title="Сделать выжимку текущей вкладки браузера"
          @click="summarizeActiveTab"
        >
          🌐 Вкладка
        </button>
      </div>
    </div>

    <form class="ask" @submit.prevent="ask">
      <button
        type="button"
        class="mic-btn"
        :class="{ rec: isRecording, speak: state.voice.phase === 'speaking' }"
        :aria-label="isRecording ? 'Остановить запись' : 'Говорить голосом'"
        :title="isRecording ? 'Нажмите, чтобы отправить' : 'Голосовой вопрос'"
        @click="toggleMic"
      >
        {{ isRecording ? "⏹" : state.voice.phase === "speaking" ? "🔊" : "🎙" }}
      </button>
      <input
        ref="field"
        v-model="draft"
        :placeholder="isRecording ? 'Слушаю вас… нажмите ⏹ для отправки' : `Спросить ${assistant}…`"
        aria-label="Вопрос ассистенту"
      />
      <button
        class="primary send-btn"
        :disabled="!draft.trim() || state.voice.phase === 'thinking' || !!quickBusy || state.sending"
        aria-label="Отправить"
      >
        ➤
      </button>
    </form>

    <div v-if="quickBusy || state.stream.tool" class="reply small muted" role="status">
      ⏳ {{ quickBusy || state.stream.tool }}
    </div>
    <div v-else-if="liveText" class="reply small scroll-reply" role="status">
      <RichText :text="liveText" />
    </div>
    <div v-else-if="state.voice.phase !== 'idle' || fastAnswer" class="reply small" role="status">
      <div v-if="state.voice.transcript" class="muted transcript">«{{ state.voice.transcript }}»</div>
      <span v-if="state.voice.phase === 'thinking' && !fastAnswer" class="muted">Думаю…</span>
      {{ fastAnswer }}
    </div>

    <div v-if="quickErr" class="small err" @click="quickErr = ''">{{ quickErr }}</div>
    <div v-if="state.voice.error" class="small err" @click="state.voice.error = ''">{{ state.voice.error }}</div>
    <div v-if="state.homeError" class="small err" @click="state.homeError = ''">{{ state.homeError }}</div>

    <div class="body scroll">
      <div v-if="!state.home" class="empty">{{ state.conn.token ? "Загружаю дом…" : "Нет подключения к ядру." }}</div>
      <template v-else>
        <HomeSummary />
        <NowView />
      </template>
    </div>
  </div>
</template>

<style scoped>
.quick { height: 100%; display: flex; flex-direction: column; gap: 8px; padding: 12px; }
header { display: flex; align-items: center; gap: 6px; }
header strong { margin-right: auto; }
.hk { padding: 2px 7px; border-radius: 999px; border: 1px solid var(--line); font-family: monospace; font-size: 11px; }
.status i { display: block; width: 8px; height: 8px; border-radius: 50%; background: var(--danger); }
.status.online i { background: var(--ok); }
.status.connecting i { background: var(--warn); }
.toolbar { display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap; }
.seg { display: inline-flex; background: var(--surface-2); border: 1px solid var(--line); border-radius: 8px; padding: 2px; }
.seg button { border: none; background: transparent; padding: 3px 8px; border-radius: 6px; font-size: 12px; cursor: pointer; color: var(--muted); }
.seg button.on { background: var(--accent); color: #fff; font-weight: 600; }
.actions { display: flex; gap: 4px; flex-wrap: wrap; }
.chip { padding: 4px 8px; border-radius: 8px; font-size: 12px; }
.ask { display: flex; gap: 6px; }
.mic-btn { min-width: 40px; padding: 0 10px; border-radius: 10px; font-size: 16px; }
.mic-btn.rec { background: var(--danger); color: #fff; border-color: var(--danger); }
.mic-btn.speak { border-color: var(--accent); }
.send-btn { min-width: 42px; }
.reply { padding: 8px 10px; border-radius: 10px; background: var(--surface-2); border: 1px solid var(--line); }
.scroll-reply { max-height: 180px; overflow-y: auto; }
.transcript { margin-bottom: 3px; font-style: italic; }
.err { color: var(--danger); cursor: pointer; }
.body { flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 10px; }
</style>
