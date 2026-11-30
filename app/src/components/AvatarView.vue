<script setup lang="ts">
/**
 * Окно персонажа: ассистент с лицом. Постоянно слушает голосовой клиент на этом компьютере (имя —
 * «Клод, …»); окно показывает, что происходит: слушает, думает, говорит — и субтитры разговора.
 * Здесь же можно написать вопрос или сказать его, удерживая кнопку: ответ прозвучит в этом окне.
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import { blinkAt, caption, frameDelay, settle, subtitlesVisible } from "../lib/avatar";
import { desktop } from "../lib/desktop";
import { askFast, player, pttStart, pttStop, refreshDesktop, serviceAction, setHandsFree, state } from "../lib/state";
import Character from "./Character.vue";

const now = ref(Date.now());
const level = ref(0);
const draft = ref("");
const field = ref<HTMLInputElement>();
let raf = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
let pressedAt = 0;

// своё окно: ответ на вопрос отсюда звучит здесь же — тогда рот следует за громкостью звука
const own = computed(() => state.voice.phase !== "idle");
const view = computed(() => {
  const s = settle(state.avatar, now.value);
  if (state.voice.phase === "recording") return { ...s, mood: "listening" as const };
  const hf = state.handsfree.mode;
  if (hf === "command" || hf === "followup") return { ...s, mood: "listening" as const };
  if (hf === "checking" && s.mood === "idle") return { ...s, mood: "heard" as const };
  if (state.voice.phase === "thinking") return { ...s, mood: "thinking" as const, user: state.voice.transcript || s.user };
  if (state.voice.phase === "speaking") return { ...s, mood: "speaking" as const, reply: state.voice.phrases.join(" ") || s.reply };
  return s;
});
const subtitles = computed(() => own.value || subtitlesVisible(state.avatar, now.value));
const name = computed(() => state.report?.name || state.assistant || "Джарвис");
const micService = computed(() => state.services.find((s) => s.unit === "jarvis-voice"));
const hearing = computed(() => state.avatar.mics > 0);
// без кнопки в этом окне и голосовой клиент компьютера — два уха на одну комнату: ответ прозвучит дважды
const twoEars = computed(() => state.handsfree.on && hearing.value && desktop.present);
const HF_TEXT: Record<string, string> = {
  passive: "",
  checking: "Слышу…",
  command: "Слушаю команду…",
  answering: "Говорю — позовите по имени, чтобы перебить",
  followup: "Можно продолжить без имени",
};
const hfHint = computed(() => (state.handsfree.mode === "passive" ? `Скажите «${name.value}» — и команду` : HF_TEXT[state.handsfree.mode] ?? ""));
const stopService = () => serviceAction("jarvis-voice", "disable");

function frame() {
  now.value = Date.now();
  const playing = player.playing;
  level.value = playing ? player.level() : 0;
  const wait = frameDelay(playing);
  if (wait) timer = setTimeout(frame, wait);
  else raf = requestAnimationFrame(frame);
}
onMounted(() => {
  frame();
  void refreshDesktop();
  field.value?.focus();
});
onUnmounted(() => {
  cancelAnimationFrame(raf);
  clearTimeout(timer);
});

function ask() {
  const text = draft.value.trim();
  if (!text) return;
  draft.value = "";
  void askFast(text);
}
// удерживать — говорить; короткое касание — «нажал, сказал, нажал», как в чате
async function down(e: PointerEvent) {
  (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
  if (state.voice.phase === "recording") return void pttStop();
  pressedAt = performance.now();
  await pttStart();
}
async function up() {
  if (state.voice.phase === "recording" && performance.now() - pressedAt >= 300) await pttStop();
}
const enableMic = () => serviceAction("jarvis-voice", "enable");
</script>

<template>
  <div class="avatar" :class="view.mood">
    <header data-tauri-drag-region>
      <strong data-tauri-drag-region>{{ name }}</strong>
      <span v-if="state.deviceRoom" class="small muted" title="Привязанная комната устройства">📍 {{ state.deviceRoom }}</span>
      <span class="status" :class="state.status" :title="state.status === 'online' ? 'Ядро на связи' : 'Нет связи с ядром'"><i></i></span>
      <button v-if="desktop.present" class="small" @click="desktop.openMain()">Открыть всё</button>
    </header>

    <main>
      <div class="stage">
        <Character :mood="view.mood" :blink="blinkAt(now)" :level="own ? level : undefined" />
      </div>
      <div class="caption" aria-live="polite">{{ (state.handsfree.on && hfHint) || caption(view.mood) }}</div>
      <div v-if="subtitles" class="subs">
        <p v-if="view.user" class="user">«{{ view.user }}»</p>
        <p v-if="view.reply" class="reply">{{ view.reply }}</p>
      </div>
      <p v-else class="hint">
        <template v-if="state.handsfree.on">Говорите как с человеком: «{{ name }}, включи свет». Когда закончите — я пойму сам.</template>
        <template v-else-if="hearing">Скажите: «{{ name }}, …» — или напишите ниже.</template>
        <template v-else>Включите «Слушать без кнопки» — и обращайтесь по имени. Или спросите кнопкой 🎙 и текстом.</template>
      </p>
    </main>

    <footer>
      <div class="mic-line small">
        <button
          class="ear" :class="{ on: state.handsfree.on }" :aria-pressed="state.handsfree.on"
          :title="state.handsfree.on ? 'Выключить: слушать только по кнопке' : 'Микрофон этого окна будет слушать всё время и откликаться на имя'"
          @click="setHandsFree(!state.handsfree.on)"
        >
          <i></i>{{ state.handsfree.on ? "Слушаю без кнопки" : "Слушать без кнопки" }}
          <span v-if="state.handsfree.on" class="meter" aria-hidden="true"><b :style="{ width: `${Math.round(state.handsfree.level * 100)}%` }"></b></span>
        </button>
        <span v-if="hearing && !state.handsfree.on" class="chip on"><i></i>Слушает компьютер</span>
        <button
          v-if="!state.handsfree.on && !hearing && micService && !micService.active" class="small" :disabled="state.serviceBusy === 'jarvis-voice'"
          title="Голосовой клиент будет слушать микрофон постоянно и запускаться вместе с системой" @click="enableMic"
        >
          Слушать всегда, даже без окна
        </button>
      </div>
      <div v-if="twoEars" class="warn small" role="alert">
        Микрофон слушают и это окно, и голосовой клиент компьютера — ответ может прозвучать дважды.
        <button v-if="micService?.active" class="small" @click="stopService">Оставить только окно</button>
      </div>
      <div v-if="state.handsfree.error" class="err small" role="alert" @click="state.handsfree.error = ''">{{ state.handsfree.error }}</div>
      <form class="ask" @submit.prevent="ask">
        <input ref="field" v-model="draft" :placeholder="`Спросить ${name}…`" aria-label="Вопрос ассистенту" />
        <button type="submit" class="primary" :disabled="!draft.trim()" aria-label="Отправить">➤</button>
        <button
          type="button" class="mic" :class="state.voice.phase" aria-label="Удерживайте и говорите"
          @pointerdown.prevent="down" @pointerup="up" @pointercancel="up" @contextmenu.prevent
        >
          🎙
        </button>
      </form>
      <div v-if="state.voice.error" class="err small" role="alert" @click="state.voice.error = ''">{{ state.voice.error }}</div>
    </footer>
  </div>
</template>

<style scoped>
.avatar {
  height: 100%; display: flex; flex-direction: column;
  background: radial-gradient(circle at 50% 38%, color-mix(in srgb, var(--ai) 14%, var(--bg)) 0%, var(--bg) 62%);
  transition: background var(--motion);
}
.avatar.listening { background: radial-gradient(circle at 50% 38%, color-mix(in srgb, var(--ok) 14%, var(--bg)) 0%, var(--bg) 62%); }
.avatar.error { background: radial-gradient(circle at 50% 38%, color-mix(in srgb, var(--danger) 12%, var(--bg)) 0%, var(--bg) 62%); }
header { display: flex; align-items: center; gap: 8px; padding: 10px 14px; user-select: none; }
header strong { margin-right: auto; }
.status i { display: block; width: 8px; height: 8px; border-radius: 50%; background: var(--danger); }
.status.online i { background: var(--ok); }
.status.connecting i { background: var(--warn); }
main { flex: 1; min-height: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 0 18px; gap: 6px; }
.stage { width: min(78vw, 46vh, 340px); aspect-ratio: 1; }
.caption { min-height: 22px; color: var(--muted); font-size: 15px; }
.subs { width: 100%; max-width: 520px; max-height: 32vh; overflow-y: auto; text-align: center; }
.subs p { margin: 4px 0; }
.user { color: var(--muted); font-size: 14px; }
.reply { font-size: 17px; line-height: 1.45; }
.hint { color: var(--muted); font-size: 14px; text-align: center; max-width: 420px; }
footer { padding: 10px 14px calc(14px + env(safe-area-inset-bottom)); display: flex; flex-direction: column; gap: 8px; }
.mic-line { display: flex; align-items: center; justify-content: center; gap: 8px; flex-wrap: wrap; }
.ear {
  display: inline-flex; align-items: center; gap: 8px; min-height: 40px; padding: 0 14px; border-radius: 999px;
  background: var(--surface); color: var(--muted); font-size: 14px;
}
.ear i { width: 9px; height: 9px; border-radius: 50%; background: var(--muted); }
.ear.on { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 50%, transparent); }
.ear.on i { background: var(--ok); animation: live 2s ease-in-out infinite; }
.meter { width: 44px; height: 6px; border-radius: 3px; background: var(--surface-2); overflow: hidden; }
.meter b { display: block; height: 100%; background: var(--ok); transition: width 80ms linear; }
.warn { text-align: center; color: var(--warn); display: flex; gap: 8px; align-items: center; justify-content: center; flex-wrap: wrap; }
.chip { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px; background: var(--surface); color: var(--muted); }
.chip i { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
.chip.on { color: var(--ok); }
.chip.on i { background: var(--ok); animation: live 2s ease-in-out infinite; }
.ask { display: flex; gap: 8px; }
.ask input { flex: 1; min-width: 0; }
.ask button { min-width: 48px; min-height: 48px; padding: 0; }
.mic { font-size: 20px; touch-action: none; user-select: none; }
.mic.recording { background: var(--danger); border-color: var(--danger); animation: live 1s infinite; }
.err { color: var(--danger); text-align: center; cursor: pointer; }
@keyframes live { 50% { opacity: .45; } }
@media (prefers-reduced-motion: reduce) { .chip.on i, .mic.recording { animation: none; } }
</style>
