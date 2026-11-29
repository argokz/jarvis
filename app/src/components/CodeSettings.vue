<script setup lang="ts">
/**
 * Claude Code в настройках: прошла ли проверка песочницы для установленной версии CLI, по каждой проверке,
 * и потолки трат. Пока проверка не пройдена, запуски кода выключены. Потолки меняются в «Настройках ядра».
 */
import { computed, onMounted, ref } from "vue";
import { money, probeChecks } from "../lib/code";
import { time } from "../lib/format";
import { probeCode, refreshCode, state } from "../lib/state";

const note = ref("");
const checks = computed(() => probeChecks(state.code?.probe?.report));

onMounted(refreshCode);

async function probe() {
  note.value = "";
  const error = await probeCode();
  note.value = error ? `❌ ${error}` : "Проверка идёт: Claude Code пробует выйти из песочницы, это пара минут и около $0.1.";
}
</script>

<template>
  <div v-if="state.code" class="card code">
    <b>Claude Code</b>
    <div class="status" :class="state.code.available ? 'ok' : 'off'">
      {{ state.code.available ? "✓ Запуски кода включены" : `Запуски выключены: ${state.code.reason || "песочница не проверена"}` }}
    </div>

    <div class="small muted">
      <template v-if="state.code.probe">
        Проверка песочницы {{ state.code.probe.ok ? "пройдена" : "не пройдена" }} · CLI {{ state.code.probe.cli_version }} ·
        {{ time(state.code.probe.ts) }}
      </template>
      <template v-else>Песочница для текущей версии Claude Code ещё не проверялась.</template>
    </div>
    <ul v-if="checks.length" class="checks">
      <li v-for="c in checks" :key="c.name" :class="{ bad: !c.ok }">
        <span aria-hidden="true">{{ c.ok ? "✓" : "✗" }}</span>
        <span><span class="sr">{{ c.ok ? "пройдено:" : "не пройдено:" }}</span> {{ c.name }}<span v-if="c.detail" class="muted"> — {{ c.detail }}</span></span>
      </li>
    </ul>

    <div class="row">
      <button :disabled="state.probing" @click="probe">{{ state.probing ? "Проверяю…" : "Проверить песочницу" }}</button>
      <span v-if="note" class="small" role="status">{{ note }}</span>
    </div>

    <dl class="caps small">
      <dt>Запуск</dt><dd>по умолчанию {{ money(state.code.default_budget) }}, не больше {{ money(state.code.max_budget) }}</dd>
      <dt>За день</dt><dd>{{ money(state.code.daily_spent) }} из {{ money(state.code.daily_cap) }}</dd>
      <dt>Одновременно</dt><dd>{{ state.code.parallel }}</dd>
      <template v-if="state.code.max_turns"><dt>Шагов</dt><dd>до {{ state.code.max_turns }}</dd></template>
      <template v-if="state.code.wall_min"><dt>Время</dt><dd>до {{ state.code.wall_min }} мин</dd></template>
      <template v-if="state.code.model"><dt>Модель</dt><dd><code>{{ state.code.model }}</code></dd></template>
      <template v-if="state.code.roots?.length"><dt>Папки</dt><dd><code>{{ state.code.roots.join(", ") }}</code></dd></template>
    </dl>
  </div>
</template>

<style scoped>
.code { display: flex; flex-direction: column; gap: 10px; }
.status { font-weight: 600; }
.status.ok { color: var(--ok); }
.status.off { color: var(--warn); }
.checks { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
.checks li { display: flex; gap: 8px; overflow-wrap: anywhere; }
.checks li > span:first-child { color: var(--ok); flex: none; width: 14px; }
.checks li.bad > span:first-child { color: var(--danger); }
.sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
.row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.row button { min-height: 44px; }
.caps { display: grid; grid-template-columns: max-content 1fr; gap: 4px 12px; margin: 0; }
.caps dt { color: var(--muted); }
.caps dd { margin: 0; overflow-wrap: anywhere; }
</style>
