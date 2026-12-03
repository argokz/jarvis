<script setup lang="ts">
import { base } from "../lib/config";
/** Кадр события камеры в чате: ассистент пишет [[cam:ID]] — здесь картинка (по короткому ключу, как в записях). */
import { onMounted, ref } from "vue";
import { mediaKey } from "../lib/mediaKey";
import { state } from "../lib/state";

const props = defineProps<{ id: string; caption: string }>();
const src = ref("");
const big = ref(false);
const failed = ref(false);

onMounted(async () => {
  try {
    const t = await mediaKey();
    src.value = `${base(state.conn)}/recordings/thumb/${encodeURIComponent(props.id)}?t=${t}`;
  } catch {
    failed.value = true;
  }
});
</script>

<template>
  <figure class="shot" :class="{ big }">
    <img v-if="src && !failed" :src="src" :alt="caption || 'Кадр с камеры'" loading="lazy" @click="big = !big" @error="failed = true" />
    <span v-else class="small muted">Кадр недоступен (запись уже удалена).</span>
    <figcaption v-if="caption" class="small muted">{{ caption }}</figcaption>
  </figure>
</template>

<style scoped>
.shot { margin: 6px 0; display: flex; flex-direction: column; gap: 4px; max-width: 360px; }
.shot.big { max-width: 100%; }
.shot img { width: 100%; border-radius: 10px; background: #000; cursor: zoom-in; }
.shot.big img { cursor: zoom-out; }
</style>
