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
// свои id градиентов у каждого экземпляра: роботов на странице несколько, а ссылка url(#id) берёт первый
// в документе — если он в скрытой панели (display: none), голова не рисовалась вовсе
const uid = `ch${Math.random().toString(36).slice(2, 8)}`;
const mouth = computed(() => (props.mood === "speaking" && props.level !== undefined && props.level > 0 ? 0.25 + props.level * 0.75 : null));
</script>

<template>
  <svg class="character" :class="[mood, { blink }]" viewBox="0 0 240 240" role="img" :aria-label="`Ассистент: ${mood}`">
    <defs>
      <!-- голова — фирменная терракота, как искра в значке; одинаково видна на светлой и тёмной теме -->
      <linearGradient :id="`${uid}-head`" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#F4A985" />
        <stop offset="100%" stop-color="#C95F3B" />
      </linearGradient>
      <radialGradient :id="`${uid}-glow`" cx="50%" cy="50%" r="50%">
        <stop offset="55%" stop-color="var(--accent)" stop-opacity=".35" />
        <stop offset="100%" stop-color="var(--accent)" stop-opacity="0" />
      </radialGradient>
    </defs>

    <!-- волны: слышу -->
    <g class="waves">
      <circle cx="120" cy="134" r="90" />
      <circle cx="120" cy="134" r="90" />
      <circle cx="120" cy="134" r="90" />
    </g>
    <circle class="halo" cx="120" cy="134" r="108" :fill="`url(#${uid}-glow)`" />

    <g class="body">
      <!-- антенна с искрой: её цвет — состояние (покой, слышу, думаю, ошибка) -->
      <line x1="120" y1="60" x2="120" y2="36" class="antenna" />
      <path class="bulb" d="M120.0 11.0 L122.3 20.5 L130.6 15.4 L125.5 23.7 L135.0 26.0 L125.5 28.3 L130.6 36.6 L122.3 31.5 L120.0 41.0 L117.7 31.5 L109.4 36.6 L114.5 28.3 L105.0 26.0 L114.5 23.7 L109.4 15.4 L117.7 20.5 Z" />
      <!-- уши -->
      <rect x="20" y="114" width="20" height="44" rx="9" class="ear" />
      <rect x="200" y="114" width="20" height="44" rx="9" class="ear" />
      <!-- голова и лицо-экран -->
      <rect x="34" y="58" width="172" height="156" rx="58" :fill="`url(#${uid}-head)`" />
      <rect x="34" y="58" width="172" height="156" rx="58" class="rim" />
      <rect x="54" y="84" width="132" height="104" rx="40" class="face" />
      <rect x="66" y="92" width="58" height="10" rx="5" class="shine" />
      <!-- глаза -->
      <g class="eyes">
        <rect class="eye" x="84" y="114" width="24" height="34" rx="12" />
        <rect class="eye" x="132" y="114" width="24" height="34" rx="12" />
        <g class="cross">
          <path d="M86 120 l20 22 M106 120 l-20 22" />
          <path d="M134 120 l20 22 M154 120 l-20 22" />
        </g>
      </g>
      <!-- рот -->
      <rect
        class="mouth" x="104" y="160" width="32" height="9" rx="4.5"
        :style="mouth !== null ? { transform: `scaleY(${mouth * 2.2})` } : undefined"
      />
    </g>

    <!-- думаю -->
    <g class="bubble">
      <circle cx="196" cy="52" r="5" />
      <circle cx="210" cy="36" r="7" />
      <circle cx="226" cy="18" r="9" />
    </g>
    <!-- разбираю -->
    <g class="dots">
      <circle cx="100" cy="232" r="5" />
      <circle cx="120" cy="232" r="5" />
      <circle cx="140" cy="232" r="5" />
    </g>
  </svg>
</template>

<style scoped>
.character { width: 100%; height: 100%; max-width: 340px; max-height: 340px; overflow: visible; }
.face { fill: #17191E; }
.rim { fill: none; stroke: rgb(255 255 255 / 0.28); stroke-width: 3; }
.shine { fill: rgb(255 255 255 / 0.07); }
.ear { fill: #B9553A; }
.eye { fill: #FFE6D6; transform-box: fill-box; transform-origin: center; transition: transform 120ms ease-out, fill 200ms; }
.mouth { fill: #FFE6D6; transform-box: fill-box; transform-origin: center; transition: transform 90ms linear; }
.antenna { stroke: #C95F3B; stroke-width: 6; stroke-linecap: round; }
.bulb { fill: #F4A985; transition: fill 200ms; }
.cross path { stroke: var(--danger); stroke-width: 5; stroke-linecap: round; opacity: 0; }
.waves circle { fill: none; stroke: var(--accent); stroke-width: 3; opacity: 0; transform-box: fill-box; transform-origin: center; }
.halo { opacity: .4; transition: opacity 300ms; }
.bubble circle, .dots circle { fill: var(--text); opacity: 0; }
.body { transform-box: fill-box; transform-origin: 50% 100%; animation: breathe 4.2s ease-in-out infinite; }

/* моргание — у всех настроений, кроме ошибки */
.blink:not(.error) .eye { transform: scaleY(.12); }

/* покой */
.idle .bulb { fill: #F4A985; }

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
