<script setup lang="ts">
/**
 * Пульт поворота IP-камеры. Короткое нажатие — шаг; удержание — камера едет, пока держите (отпустили — стоп).
 * Позиции 1–4: нажатие — вернуться, долгое нажатие — запомнить текущий вид.
 */
import { onUnmounted, ref } from "vue";
import { api } from "../lib/state";

const props = defineProps<{ id: string; dark?: boolean }>();
const error = ref("");
const note = ref("");
const HOLD_MS = 350;
let timer: ReturnType<typeof setTimeout> | undefined;
let holding = "";

async function send(key: string, value: string | number) {
  error.value = "";
  try {
    await api.cameraControlSet(props.id, key, value);
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  }
}

function down(dir: string, e: PointerEvent) {
  (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
  clearTimeout(timer);
  timer = setTimeout(() => {
    holding = dir;
    void send("move_hold", dir);
  }, HOLD_MS);
}

function up(dir: string) {
  clearTimeout(timer);
  timer = undefined;
  if (holding) {
    holding = "";
    void send("move", "stop");
  } else {
    void send("move", dir);
  }
}

function cancel() {
  clearTimeout(timer);
  if (holding) {
    holding = "";
    void send("move", "stop");
  }
}

// позиции: нажатие — вернуться, удержание — запомнить
let pTimer: ReturnType<typeof setTimeout> | undefined;
let pSaved = false;
function pDown(n: number) {
  pSaved = false;
  pTimer = setTimeout(() => {
    pSaved = true;
    void send("preset_set", n).then(() => (note.value = error.value ? "" : `Вид запомнен как позиция ${n}`));
  }, 700);
}
function pCancel() {
  clearTimeout(pTimer);
}
function pUp(n: number) {
  clearTimeout(pTimer);
  if (!pSaved) {
    note.value = "";
    void send("preset_goto", n);
  }
}

onUnmounted(cancel);
const ARROWS = [
  { dir: "up", label: "Вверх", glyph: "▲", area: "up" },
  { dir: "left", label: "Влево", glyph: "◀", area: "left" },
  { dir: "right", label: "Вправо", glyph: "▶", area: "right" },
  { dir: "down", label: "Вниз", glyph: "▼", area: "down" },
];
</script>

<template>
  <div class="ptz" :class="{ dark }">
    <div class="pad">
      <button
        v-for="a in ARROWS" :key="a.dir" type="button" class="arrow" :style="{ gridArea: a.area }"
        :aria-label="`${a.label} (удерживайте — плавно)`" :title="`${a.label}: нажмите — шаг, удерживайте — плавно`"
        @pointerdown.prevent="down(a.dir, $event)" @pointerup="up(a.dir)" @pointercancel="cancel" @contextmenu.prevent
      >{{ a.glyph }}</button>
      <button type="button" class="arrow home" style="grid-area: mid" aria-label="Исходное положение" title="Исходное положение" @click="send('move', 'home')">⌂</button>
    </div>
    <div class="presets" aria-label="Позиции: нажмите — вернуться, удерживайте — запомнить">
      <button
        v-for="n in 4" :key="n" type="button" class="small"
        :title="`Позиция ${n}: нажмите — вернуться, удерживайте — запомнить текущий вид`"
        @pointerdown.prevent="pDown(n)" @pointerup="pUp(n)" @pointercancel="pCancel" @contextmenu.prevent
      >{{ n }}</button>
      <span class="small hint">позиции: нажать — перейти, удержать — запомнить</span>
    </div>
    <div v-if="error" class="err small">❌ {{ error }}</div>
    <div v-else-if="note" class="small">{{ note }}</div>
  </div>
</template>

<style scoped>
.ptz { display: flex; flex-direction: column; align-items: center; gap: 8px; }
.pad {
  display: grid; gap: 6px; grid-template-columns: repeat(3, 52px); grid-template-rows: repeat(3, 52px);
  grid-template-areas: ". up ." "left mid right" ". down .";
}
.arrow {
  width: 52px; height: 52px; padding: 0; border-radius: 50%; font-size: 18px;
  touch-action: none; user-select: none; -webkit-user-select: none;
}
.arrow:active { background: color-mix(in srgb, var(--accent) 30%, var(--surface)); border-color: var(--accent); }
.home { font-size: 20px; }
.presets { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; justify-content: center; }
.presets button { min-width: 40px; touch-action: none; user-select: none; }
.hint { color: var(--muted); }
.dark .hint { color: #bbb; }
.dark .arrow, .dark .presets button { background: rgb(255 255 255 / 0.12); border-color: rgb(255 255 255 / 0.25); color: #fff; }
.err { color: var(--danger); }
</style>
