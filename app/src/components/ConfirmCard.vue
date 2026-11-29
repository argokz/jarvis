<script setup lang="ts">
/**
 * Карточка «нужно подтверждение»: заголовок и подробности от ядра, «Подтвердить» и «Отклонить».
 * Вопрос о запуске Claude Code ведёт к самому запуску; если ответить можно только здесь — так и пишем.
 */
import { computed, ref } from "vue";
import type { Confirmation } from "../lib/api";
import { channelName } from "../lib/format";
import { openRun, resolveConfirmation } from "../lib/state";

const props = defineProps<{ c: Confirmation; inRun?: boolean }>(); // inRun — карточка уже внутри запуска
const left = computed(() => Math.max(0, Math.round((props.c.expires * 1000 - Date.now()) / 60000)));
const appOnly = computed(() => !!props.c.approvers && !props.c.approvers.includes("telegram"));
const leftText = computed(() => (left.value >= 120 ? `~${Math.round(left.value / 60)} ч` : `~${left.value} мин`));

// ответ идёт — обе кнопки заняты: второй тап отправил бы ещё один ответ и получил бы ложную ошибку
const busy = ref(false);
const error = ref("");
async function answer(approve: boolean) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    error.value = await resolveConfirmation(props.c.id, approve);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="card confirm">
    <div class="title">{{ c.title }}</div>
    <pre v-if="c.details" class="details">{{ c.details }}</pre>
    <div class="small muted">
      {{ channelName(c.channel) }} · осталось {{ leftText }}<span v-if="appOnly"> · только в приложении</span>
    </div>
    <div class="actions">
      <button class="primary" :disabled="busy" :aria-busy="busy" @click="answer(true)">Подтвердить</button>
      <button class="danger" :disabled="busy" @click="answer(false)">Отклонить</button>
      <button v-if="c.link?.run && !inRun" class="open" @click="openRun(c.link.run)">Открыть запуск</button>
    </div>
    <div v-if="error" class="small err" role="status">❌ {{ error }}</div>
  </div>
</template>

<style scoped>
.confirm { border-color: var(--warn); }
.title { font-weight: 600; overflow-wrap: anywhere; }
.details {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 12px;
  max-height: 160px;
  overflow: auto;
  background: var(--surface-2);
  padding: 8px;
  border-radius: 8px;
  margin: 8px 0;
}
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.actions button { min-height: 44px; }
.open { margin-left: auto; }
.err { margin-top: 8px; padding: 8px 10px; border-radius: 10px; background: color-mix(in srgb, var(--danger) 16%, transparent); overflow-wrap: anywhere; }
</style>
