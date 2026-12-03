<script setup lang="ts">
/**
 * Плитка устройства. Нажатие переключает, протяжка по горизонтали меняет уровень (яркость, громкость,
 * положение) — заливка следует за пальцем, команда уходит, когда палец отпустили. Долгое нажатие,
 * правая кнопка или «⋯» открывают карточку. С клавиатуры: Enter и пробел переключают.
 */
import { computed, ref } from "vue";
import type { HomeItem } from "../lib/api";
import { Gesture, levelAt, LONG_MS } from "../lib/gesture";
import { type Before, iconOf, isPress, levelOf, shortName, snapshot, stateText, tileState, tone } from "../lib/home";
import { homeAct, state } from "../lib/state";
import Icon from "./Icon.vue";

// plain — без карточки и настроек (простой профиль); big — крупная плитка
const props = defineProps<{ item: HomeItem; short?: boolean; room?: boolean; plain?: boolean; big?: boolean }>();

const gesture = new Gesture();
let held: { before: Before; rect: DOMRect; timer: ReturnType<typeof setTimeout> } | null = null;
const dragging = ref(false);
const dragLevel = computed(() => levelOf(props.item));
const open = () => {
  if (!props.plain) state.sheet = props.item.entity_id;
};

function tap() {
  const i = props.item;
  if (!i.available) open();
  else void homeAct(i, isPress(i) ? "on" : i.on ? "off" : "on");
}
function down(e: PointerEvent) {
  if (e.button !== 0) return;
  gesture.down(e.clientX, e.clientY, e.timeStamp);
  const timer = setTimeout(() => {
    if (!gesture.still) return;
    gesture.cancel();
    open();
  }, LONG_MS);
  held = { before: snapshot(props.item), rect: (e.currentTarget as HTMLElement).getBoundingClientRect(), timer };
}
function move(e: PointerEvent) {
  if (!held) return;
  const level = levelOf(props.item);
  if (!gesture.move(e.clientX, e.clientY, !!level) || !level) return;
  if (!dragging.value) (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
  dragging.value = true;
  const value = levelAt(e.clientX, held.rect.left, held.rect.width);
  if (level.action === "brightness") Object.assign(props.item, { brightness: value, on: true });
  else if (level.action === "volume") props.item.volume = value;
  else props.item.position = value;
}
function up(e: PointerEvent) {
  if (!held) return;
  const { before, timer } = held;
  clearTimeout(timer);
  held = null;
  dragging.value = false;
  const outcome = gesture.up(e.timeStamp);
  const level = levelOf(props.item);
  if (outcome === "tap") tap();
  else if (outcome === "drag" && level) void homeAct(props.item, level.action, level.value, before);
}
function cancel() {
  if (!held) return;
  clearTimeout(held.timer);
  if (dragging.value) Object.assign(props.item, held.before);
  held = null;
  dragging.value = false;
  gesture.cancel();
}
function fill(): string {
  const level = levelOf(props.item);
  if (props.item.on) return `${level ? level.value : 100}%`;
  return level && props.item.domain !== "light" ? `${level.value}%` : "0%";
}
</script>

<template>
  <div
    class="tile" :class="[tone(item), { on: item.on, gone: !item.available, waits: state.homePending[item.entity_id], drag: dragging, big }]"
    :style="{ '--fill': fill() }"
    role="button" tabindex="0" :aria-pressed="item.on ?? undefined" :aria-label="`${item.name}: ${stateText(item) || 'нажать'}`"
    @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="cancel"
    @keydown.enter.prevent="tap" @keydown.space.prevent="tap" @contextmenu.prevent="open"
  >
    <span class="icon-box" aria-hidden="true">
      <span class="icon">{{ iconOf(item) }}</span>
    </span>
    <span class="text">
      <b>{{ short ? shortName(item, true) : item.name }}</b>
      <small>{{ [tileState(item), room ? item.area : ""].filter(Boolean).join(" · ") }}</small>
    </span>
    <span v-if="dragging && dragLevel" class="drag-val">{{ dragLevel.value }}%</span>
    <i v-else-if="state.homePending[item.entity_id]" class="sync-dot" title="Отправляю команду…"></i>
    <template v-if="!plain">
      <span v-if="item.exposed" class="voice" title="Управляется голосом" aria-label="Управляется голосом">
        <Icon name="mic" :size="12" />
      </span>
      <button class="more ghost" aria-label="Подробности и настройки" @pointerdown.stop @keydown.stop @click.stop="open">
        <Icon name="dots" :size="16" />
      </button>
    </template>
  </div>
</template>

<style scoped>
.tile {
  --tone: var(--ok);
  position: relative; overflow: hidden; isolation: isolate;
  min-height: 78px; padding: 12px 38px 12px 12px;
  display: flex; align-items: center; gap: 11px;
  background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
  cursor: pointer; user-select: none; -webkit-user-select: none;
  touch-action: pan-y;
  transition:
    background-color var(--motion),
    border-color var(--motion),
    box-shadow var(--motion),
    opacity var(--motion),
    transform 100ms ease;
}
.tile.big { min-height: 116px; padding: 16px; gap: 14px; }
.tile.big .icon-box { width: 54px; height: 54px; border-radius: 15px; }
.tile.big .icon { font-size: 32px; }
.tile.big .text b { font-size: 18px; }
.tile.big .text small { font-size: 15px; }

.tile.light { --tone: var(--light); }
.tile.ai { --tone: var(--ai); }
.tile.heat { --tone: var(--heat); }
.tile.cool { --tone: var(--cool); }

/* Уровень (яркость, громкость) — плотная заливка цветом устройства слева направо, без полупрозрачности */
.tile::before {
  content: ""; position: absolute; inset: 0 auto 0 0; width: var(--fill); z-index: -1;
  background: color-mix(in srgb, var(--tone) 20%, var(--surface));
  transition: width var(--motion);
}
.tile.drag::before { transition: none; }
/* Включено — рамка и значок в цвете устройства; выключено — нейтрально, но имя читается так же */
.tile.on { border-color: color-mix(in srgb, var(--tone) 60%, var(--surface)); }
.tile:not(.on) .icon { filter: grayscale(1); opacity: 0.75; }
.tile.gone { opacity: 0.5; }
.tile.waits { opacity: 0.85; }
@media (hover: hover) { .tile:hover { border-color: var(--line-strong); } }
@media (hover: hover) { .tile.on:hover { border-color: var(--tone); } }
.tile:active { transform: scale(0.98); }
.tile:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

.icon-box {
  width: 38px; height: 38px; border-radius: 11px; flex: none;
  display: flex; align-items: center; justify-content: center;
  background: var(--surface-2);
  transition: background-color var(--motion);
}
.tile.on .icon-box {
  background: color-mix(in srgb, var(--tone) 32%, var(--surface));
}
.icon { font-size: 21px; line-height: 1; transition: filter var(--motion), opacity var(--motion); }

.text { display: flex; flex-direction: column; min-width: 0; gap: 2px; }
.text b {
  font-weight: 600; font-size: 14px; line-height: 1.25;
  overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
}
.text small { color: var(--muted); font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

.drag-val {
  position: absolute; top: 8px; right: 38px;
  font-size: 12px; font-weight: 700;
  padding: 1px 7px; border-radius: 999px;
  background: var(--surface); border: 1px solid var(--line-strong);
}
.sync-dot {
  position: absolute; left: 8px; top: 8px;
  width: 6px; height: 6px; border-radius: 50%;
  background: var(--accent);
  animation: sync-pulse 900ms ease-in-out infinite;
}
@keyframes sync-pulse { 50% { opacity: 0.25; transform: scale(0.75); } }

.voice {
  position: absolute; right: 11px; bottom: 8px;
  color: var(--muted); opacity: 0.72;
}
.tile.on .voice { color: var(--text); opacity: 0.8; }

.more {
  position: absolute; top: 2px; right: 2px; width: 36px; height: 36px; min-width: 36px; min-height: 36px;
  padding: 0; color: var(--muted); border-radius: 10px;
}
.more:hover { color: var(--text); }
/* Телефон и планшет: плитка в сетке ~160–200 px, и в строку «иконка + имя + ⋯» имени оставалось ~60 px —
   названия рвались посреди слова. Иконка — сверху, имя — во всю ширину плитки под ней. */
@media (max-width: 899px) {
  .tile:not(.big) {
    flex-direction: column; align-items: flex-start; gap: 8px;
    min-height: 104px; padding: 10px 12px 12px;
  }
  .tile:not(.big) .icon-box { width: 36px; height: 36px; border-radius: 11px; }
  .tile:not(.big) .text { width: 100%; }
  .tile:not(.big) .text b { hyphens: auto; overflow-wrap: break-word; }
  .tile:not(.big) .text small { padding-right: 16px; }
}
@media (prefers-reduced-motion: reduce) { .tile, .tile::before, .sync-dot { transition: none; animation: none; } }
</style>
