<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { isActive } from "../lib/code";
import { channelName, time } from "../lib/format";
import { describe, type Entry } from "../lib/journal";
import { api, cancelChat, cancelRun, openRun, refreshAll, scheduleAction, state } from "../lib/state";
import ConfirmCard from "./ConfirmCard.vue";
import Icon from "./Icon.vue";

type Filter = "all" | Entry["area"];
const FILTERS: [Filter, string][] = [
  ["all", "Всё"], ["home", "Дом"], ["agent", "Агент"], ["code", "Код"],
  ["pc", "Компьютер"], ["time", "Время"], ["web", "Интернет"], ["access", "Доступ"],
];
const filter = ref<Filter>("all");
const remoteAgentBusy = ref(false);
const remoteScenarios = ref<string[]>([]);

async function loadActive() {
  if (state.role !== "owner") return;
  try {
    const got = await api.activeTasks();
    remoteAgentBusy.value = got.agent_busy;
    remoteScenarios.value = got.scenarios;
  } catch {
    /* живой поток уже есть в state */
  }
}

async function reload() {
  await Promise.all([refreshAll(), loadActive()]);
}

onMounted(() => void loadActive());

const activeRuns = computed(() => Object.values(state.runs).filter(isActive));
const agentRunning = computed(() => state.sending || state.stream.active || remoteAgentBusy.value);
const runningScenarios = computed(() => {
  const s = new Set(remoteScenarios.value);
  if (state.scenarioRunning) s.add(state.scenarioRunning);
  return [...s];
});
const hasActiveWork = computed(
  () => agentRunning.value || activeRuns.value.length > 0 || runningScenarios.value.length > 0,
);

function goToRun(id: string) {
  state.tab = "projects";
  openRun(id);
}

async function stopAgent() {
  await cancelChat();
  remoteAgentBusy.value = false;
}

const names = computed(() => new Map((state.home?.items ?? []).map((i) => [i.entity_id, i.name])));
const deviceName = (id: string) => names.value.get(id) ?? (id.split(".")[1] ?? id).replace(/_/g, " ");
const feed = computed(() =>
  state.journal
    .filter((j) => !["user", "assistant", "tool_result", "timing", "prewarm"].includes(j.kind))
    .map((j) => ({ ...j, entry: describe(j, deviceName) }))
    .filter((j) => filter.value === "all" || j.entry.area === filter.value),
);
const kindIcon = (k: string) => ({ timer: "⏱️", reminder: "📌", alarm: "⏰" })[k] ?? "•";
</script>

<template>
  <div class="page scroll">
    <section v-if="hasActiveWork" class="live-work">
      <h3>Выполняется сейчас</h3>
      <div class="card list-card live-card">
        <div v-if="agentRunning" class="row">
          <span class="ic-pill pulse-ic">🤖</span>
          <div class="body">
            <div><b>Ход агента</b></div>
            <div class="small muted">{{ state.stream.tool || "выполняет поручение…" }}</div>
          </div>
          <button class="small" @click="state.tab = 'chat'">В чат</button>
          <button class="small danger" @click="stopAgent">Стоп</button>
        </div>

        <div v-for="sc in runningScenarios" :key="sc" class="row">
          <span class="ic-pill pulse-ic">⚡</span>
          <div class="body">
            <div><b>Сценарий «{{ sc }}»</b></div>
            <div class="small muted">выполняются шаги по порядку</div>
          </div>
          <button class="small" @click="state.tab = 'scenarios'">Открыть</button>
        </div>

        <div v-for="run in activeRuns" :key="run.id" class="row">
          <span class="ic-pill pulse-ic">🛠️</span>
          <div class="body">
            <div><b>Claude Code · {{ run.project }}</b></div>
            <div class="small muted detail">{{ run.task }} (шаг {{ run.turns }})</div>
          </div>
          <button class="small" @click="goToRun(run.id)">Открыть</button>
          <button class="small danger" @click="cancelRun(run.id)">Стоп</button>
        </div>
      </div>
    </section>

    <section v-if="state.confirmations.length" class="confirms">
      <h3>Нужно подтверждение</h3>
      <ConfirmCard v-for="c in state.confirmations" :key="c.id" :c="c" />
    </section>

    <section v-if="state.schedule.length" class="planned">
      <h3>Запланировано</h3>
      <div class="card list-card">
        <div v-for="s in state.schedule" :key="s.id" class="row" :class="{ ringing: s.state === 'ringing' }">
          <span class="ic-pill">{{ kindIcon(s.kind) }}</span>
          <div class="body">
            <div><b>{{ s.title }}</b></div>
            <div class="small muted">{{ s.state === "ringing" ? "🔔 звенит сейчас" : time(s.due) }}</div>
          </div>
          <button v-if="s.state === 'ringing'" class="small primary" @click="scheduleAction(s.id, 'stop')">Стоп</button>
          <button v-else class="small danger" @click="scheduleAction(s.id, 'cancel')">Отменить</button>
        </div>
      </div>
    </section>

    <div class="head">
      <h3>Что происходило</h3>
      <button class="small" @click="reload">
        <Icon name="refresh" :size="15" />
        <span>Обновить</span>
      </button>
    </div>

    <div class="filters" role="tablist" aria-label="Что показывать">
      <button
        v-for="[id, label] in FILTERS" :key="id" class="pill" :class="{ active: filter === id }"
        role="tab" :aria-selected="filter === id" @click="filter = id"
      >
        {{ label }}
      </button>
    </div>

    <div v-if="!feed.length" class="empty">
      Пока пусто. Здесь появятся действия ассистента, команды с вкладки «Дом», срабатывания и отказы.
    </div>
    <div v-else class="card list-card">
      <div v-for="j in feed" :key="j.id" class="row" :class="{ bad: j.entry.bad }">
        <span class="ic-pill" aria-hidden="true">{{ j.entry.icon }}</span>
        <div class="body">
          <div class="what">{{ j.entry.title }}</div>
          <div v-if="j.entry.detail" class="small muted detail">{{ j.entry.detail }}</div>
        </div>
        <div class="when small muted">
          <div>{{ time(j.ts) }}</div>
          <div>{{ channelName(j.channel) }}</div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
h3 { margin: 4px 0; font-size: 16px; }
.head { display: flex; justify-content: space-between; align-items: center; }
.confirms, .planned, .live-work { display: flex; flex-direction: column; gap: 8px; }
.live-card { border-color: color-mix(in srgb, var(--accent) 42%, var(--line)); }
.pulse-ic { animation: pulse-glow 1.8s ease-in-out infinite; }
@keyframes pulse-glow {
  0%, 100% { transform: scale(1); opacity: 1; }
  50% { transform: scale(1.06); opacity: 0.78; }
}
.list-card { padding: 4px 14px; display: flex; flex-direction: column; }
.row { display: flex; align-items: center; gap: 11px; padding: 10px 0; border-bottom: 1px solid var(--line); }
.row:last-child { border-bottom: 0; }
.row .body { min-width: 0; overflow-wrap: anywhere; flex: 1; display: flex; flex-direction: column; gap: 2px; }
.row.bad .what { color: var(--danger); }
.ic-pill {
  width: 34px; height: 34px; border-radius: 10px;
  display: flex; align-items: center; justify-content: center;
  background: color-mix(in srgb, var(--surface-2) 75%, transparent);
  font-size: 17px; flex: none;
}
.row.bad .ic-pill { background: color-mix(in srgb, var(--danger) 15%, var(--surface-2)); }
.what { font-weight: 550; }
.detail { overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
.when { text-align: right; flex: none; white-space: nowrap; font-size: 12px; }
.filters { display: flex; gap: 7px; overflow-x: auto; scrollbar-width: none; padding-bottom: 2px; flex: none; }
.filters::-webkit-scrollbar { display: none; }
.pill { border-radius: 999px; padding: 0 14px; min-height: 36px; font-size: 13px; white-space: nowrap; flex: none; }
.pill.active {
  border-color: color-mix(in srgb, var(--accent) 55%, transparent);
  background: color-mix(in srgb, var(--accent) 14%, var(--surface-2));
  color: var(--accent);
  font-weight: 600;
}
</style>
