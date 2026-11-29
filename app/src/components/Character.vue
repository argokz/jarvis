<script setup lang="ts">
/**
 * Персонаж: круглая голова с лицом-экраном. Настроение задаёт позу и анимацию:
 * покой — дышит и моргает; слушает — кольца волн и широко открытые глаза; разбирает — бегущие точки;
 * думает — взгляд вверх и пузырь с точками; говорит — рот двигается; ошибка — короткое «×_×».
 * level (0–1) — громкость своего звука, когда ответ играет в этом же окне: рот открывается по нему.
 */
import { computed } from "vue";
import type { Mood } from "../lib/avatar";

const props = defineProps<{ mood: Mood; blink: boolean; level?: number }>();
const mouth = computed(() => (props.mood === "speaking" && props.level !== undefined && props.level > 0 ? 0.25 + props.level * 0.75 : null));
</script>

<template>
  <svg class="character" :class="[mood, { blink }]" viewBox="0 0 240 240" role="img" :aria-label="`Ассистент: ${mood}`">
    <defs>
      <radialGradient id="head" cx="38%" cy="32%" r="75%">
        <stop offset="0%" stop-color="var(--ai)" stop-opacity="1" />
        <stop offset="100%" stop-color="color-mix(in srgb, var(--ai) 45%, #0F1115)" />
      </radialGradient>
      <radialGradient id="glow" cx="50%" cy="50%" r="50%">
        <stop offset="60%" stop-color="var(--ai)" stop-opacity=".35" />
        <stop offset="100%" stop-color="var(--ai)" stop-opacity="0" />
      </radialGradient>
    </defs>

    <!-- волны: слышу -->
    <g class="waves">
      <circle cx="120" cy="128" r="86" />
      <circle cx="120" cy="128" r="86" />
      <circle cx="120" cy="128" r="86" />
    </g>
    <circle class="halo" cx="120" cy="128" r="104" fill="url(#glow)" />

    <g class="body">
      <!-- антенна -->
      <line x1="120" y1="40" x2="120" y2="22" class="antenna" />
      <circle cx="120" cy="18" r="7" class="bulb" />
      <!-- голова -->
      <circle cx="120" cy="128" r="84" fill="url(#head)" />
      <rect x="58" y="88" width="124" height="88" rx="40" class="face" />
      <!-- глаза -->
      <g class="eyes">
        <rect class="eye" x="84" y="112" width="20" height="28" rx="10" />
        <rect class="eye" x="136" y="112" width="20" height="28" rx="10" />
        <g class="cross">
          <path d="M84 116 l20 20 M104 116 l-20 20" />
          <path d="M136 116 l20 20 M156 116 l-20 20" />
        </g>
      </g>
      <!-- рот -->
      <rect
        class="mouth" x="104" y="152" width="32" height="10" rx="5"
        :style="mouth !== null ? { transform: `scaleY(${mouth * 2.2})` } : undefined"
      />
    </g>

    <!-- думаю -->
    <g class="bubble">
      <circle cx="186" cy="56" r="5" />
      <circle cx="200" cy="40" r="7" />
      <circle cx="218" cy="22" r="9" />
    </g>
    <!-- разбираю -->
    <g class="dots">
      <circle cx="100" cy="226" r="5" />
      <circle cx="120" cy="226" r="5" />
      <circle cx="140" cy="226" r="5" />
    </g>
  </svg>
</template>

<style scoped>
.character { width: 100%; height: 100%; max-width: 340px; max-height: 340px; overflow: visible; }
.face { fill: #0F1115; opacity: .9; }
.eye { fill: var(--cool); transform-box: fill-box; transform-origin: center; transition: transform 120ms ease-out, fill 200ms; }
.mouth { fill: var(--cool); transform-box: fill-box; transform-origin: center; transition: transform 90ms linear; }
.antenna { stroke: color-mix(in srgb, var(--ai) 70%, #fff); stroke-width: 4; stroke-linecap: round; }
.bulb { fill: var(--muted); transition: fill 200ms; }
.cross path { stroke: var(--danger); stroke-width: 5; stroke-linecap: round; opacity: 0; }
.waves circle { fill: none; stroke: var(--ai); stroke-width: 3; opacity: 0; transform-box: fill-box; transform-origin: center; }
.halo { opacity: .4; transition: opacity 300ms; }
.bubble circle, .dots circle { fill: var(--text); opacity: 0; }
.body { transform-box: fill-box; transform-origin: 50% 100%; animation: breathe 4.2s ease-in-out infinite; }

/* моргание — у всех настроений, кроме ошибки */
.blink:not(.error) .eye { transform: scaleY(.12); }

/* покой */
.idle .bulb { fill: var(--muted); }

/* слушаю */
.listening .bulb { fill: var(--ok); }
.listening .eye { transform: scaleY(1.12); fill: var(--ok); }
.listening .halo { opacity: .9; }
.listening .waves circle { animation: wave 1.8s ease-out infinite; }
.listening .waves circle:nth-child(2) { animation-delay: .6s; }
.listening .waves circle:nth-child(3) { animation-delay: 1.2s; }

/* разбираю */
.heard .bulb { fill: var(--ok); }
.heard .dots circle { animation: dot 1s ease-in-out infinite; }
.heard .dots circle:nth-child(2) { animation-delay: .15s; }
.heard .dots circle:nth-child(3) { animation-delay: .3s; }

/* думаю */
.thinking .bulb { fill: var(--warn); animation: pulse 1s ease-in-out infinite; }
.thinking .eyes { transform: translate(-6px, -8px); transition: transform 300ms ease-out; }
.thinking .eye { transform: scaleY(.85); }
.thinking .bubble circle { animation: dot 1.4s ease-in-out infinite; }
.thinking .bubble circle:nth-child(2) { animation-delay: .25s; }
.thinking .bubble circle:nth-child(3) { animation-delay: .5s; }

/* говорю */
.speaking .bulb { fill: var(--ai); }
.speaking .halo { opacity: .7; }
.speaking .mouth { animation: talk .32s ease-in-out infinite alternate; }
.speaking .mouth[style] { animation: none; } /* есть громкость своего звука — рот следует за ней */

/* ошибка */
.error .eye { opacity: 0; }
.error .cross path { opacity: 1; }
.error .bulb { fill: var(--danger); }
.error .body { animation: shake .4s ease-in-out 2; }

@keyframes breathe { 50% { transform: scale(1.025); } }
@keyframes wave { from { transform: scale(1); opacity: .7; } to { transform: scale(1.35); opacity: 0; } }
@keyframes dot { 0%, 100% { opacity: .15; } 50% { opacity: .95; } }
@keyframes pulse { 50% { opacity: .4; } }
@keyframes talk { from { transform: scaleY(.6); } to { transform: scaleY(2.4); } }
@keyframes shake { 25% { transform: translateX(-6px); } 75% { transform: translateX(6px); } }

@media (prefers-reduced-motion: reduce) {
  .body, .waves circle, .bubble circle, .dots circle, .bulb, .mouth { animation: none !important; }
  .listening .waves circle:first-child, .thinking .bubble circle, .heard .dots circle { opacity: .6; }
  .speaking .mouth { transform: scaleY(1.8); }
}
</style>
