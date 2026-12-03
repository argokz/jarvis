<script setup lang="ts">
/**
 * Знак Jarvis: тёплая искра (src-tauri/icons/source — из того же рисунка сделаны значки приложения)
 * и словесный знак. size — высота искры; alive — искра медленно «дышит» (экран входа).
 */
import spark from "../assets/spark.svg";

withDefaults(defineProps<{ size?: number; word?: boolean; alive?: boolean }>(), { size: 28, word: true, alive: false });
</script>

<template>
  <span class="logo" :style="{ '--s': `${size}px` }">
    <img :src="spark" alt="" class="spark" :class="{ alive }" :width="size" :height="size" />
    <span v-if="word" class="word">Jarvis</span>
  </span>
</template>

<style scoped>
.logo { display: inline-flex; align-items: center; gap: calc(var(--s) * 0.32); }
.spark { width: var(--s); height: var(--s); flex: none; filter: drop-shadow(0 0 calc(var(--s) * 0.18) color-mix(in srgb, var(--accent) 45%, transparent)); }
.spark.alive { animation: breathe 6s ease-in-out infinite; }
.word {
  font-size: calc(var(--s) * 0.82); font-weight: 750; letter-spacing: -0.035em; line-height: 1;
  color: var(--text);
}
@keyframes breathe {
  0%, 100% { transform: rotate(0deg) scale(1); }
  50% { transform: rotate(15deg) scale(1.06); }
}
@media (prefers-reduced-motion: reduce) { .spark.alive { animation: none; } }
</style>
