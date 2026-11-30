<script setup lang="ts">
/**
 * Проекты из vault и запуски Claude Code в них (только владельцу).
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import type { Candidate, Project } from "../lib/api";
import { isActive, money, pinOf, projectRuns, runChip } from "../lib/code";
import { addProject, api, probeCode, refreshCode, refreshProjects, refreshRuns, state } from "../lib/state";
import Icon from "./Icon.vue";
import VaultPanel from "./VaultPanel.vue";

const mode = ref<"projects" | "vault">("projects");
const candidates = ref<Candidate[] | null>(null);
const picking = ref(false);
const note = ref("");
const busy = ref("");
const now = ref(Date.now() / 1000);

let tick: ReturnType<typeof setInterval> | undefined;
onMounted(() => {
  void refreshProjects();
  void refreshRuns();
  void refreshCode();
  tick = setInterval(() => {
    if (Object.values(state.runs).some(isActive)) now.value = Date.now() / 1000;
  }, 1000);
});
onBeforeUnmount(() => clearInterval(tick));

const stack = (p: Record<string, unknown>) => (Array.isArray(p.stack) ? (p.stack as string[]).join(" · ") : "");
const chip = (p: Project) => {
  const id = pinOf(p)?.active_run;
  return runChip((id && state.runs[id]) || projectRuns(state.runs, p.id)[0], now.value);
};
const unavailable = computed(() => state.code && !state.code.available);
const codePct = computed(() => {
  if (!state.code || state.code.daily_cap <= 0) return 0;
  return Math.min(100, Math.round((state.code.daily_spent / state.code.daily_cap) * 100));
});

async function refresh() {
  await Promise.all([refreshProjects(), refreshRuns(), refreshCode()]);
}
async function pick() {
  picking.value = !picking.value;
  note.value = "";
  if (!picking.value) return;
  candidates.value = null;
  try {
    candidates.value = await api.candidates();
  } catch (e) {
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
  }
}
async function add(c: Candidate) {
  busy.value = c.path;
  note.value = "";
  try {
    const error = await addProject(c.path);
    if (error) {
      note.value = `❌ ${c.name}: ${error}`;
      return;
    }
    note.value = `✅ ${c.name} подключён — задайте команду тестов в карточке проекта.`;
    candidates.value = (candidates.value ?? []).map((x) => (x.path === c.path ? { ...x, registered: true } : x));
  } finally {
    busy.value = "";
  }
}
async function probe() {
  const error = await probeCode();
  if (error) note.value = `❌ ${error}`;
}
</script>

<template>
  <div class="page scroll">
    <div class="head">
      <div class="seg" role="tablist">
        <button type="button" class="small" :class="{ on: mode === 'projects' }" @click="mode = 'projects'">Проекты</button>
        <button type="button" class="small" :class="{ on: mode === 'vault' }" @click="mode = 'vault'">📚 База знаний</button>
      </div>
      <div v-if="mode === 'projects'" class="row">
        <button class="small" :class="{ on: picking }" :aria-expanded="picking" @click="pick">
          <Icon name="plus" :size="15" />
          <span>Добавить</span>
        </button>
        <button class="small" @click="refresh">
          <Icon name="refresh" :size="15" />
          <span>Обновить</span>
        </button>
      </div>
    </div>

    <VaultPanel v-if="mode === 'vault'" />
    <template v-else>

    <div v-if="unavailable" class="banner" role="status">
      <Icon name="alert" :size="18" />
      <span>Запуски Claude Code выключены: {{ state.code!.reason || "песочница не проверена" }}</span>
      <button class="small" :disabled="state.probing" @click="probe">{{ state.probing ? "Проверяю…" : "Проверить песочницу" }}</button>
    </div>
    <div v-else-if="state.code" class="card spend-bar">
      <div class="spend-top small">
        <span class="muted">Расход Claude Code за сегодня</span>
        <b>{{ money(state.code.daily_spent) }} из {{ money(state.code.daily_cap) }}</b>
      </div>
      <div class="bar"><i :style="{ width: `${codePct}%` }"></i></div>
    </div>

    <section v-if="picking" class="card picker">
      <b>Папки в ~/projects</b>
      <div v-if="!candidates && !note" class="small muted">Ищу репозитории…</div>
      <div v-else-if="candidates && !candidates.length" class="small muted">Подходящих git-репозиториев не нашлось.</div>
      <div v-for="c in candidates ?? []" :key="c.path" class="cand">
        <div class="body">
          <b>{{ c.name }}</b>
          <div class="small muted">{{ [c.branch, c.slug || c.origin || "без origin"].filter(Boolean).join(" · ") }}</div>
          <div v-if="c.dirty" class="small warn">{{ c.dirty }} незакоммиченных — в запуск не попадут</div>
          <div v-if="c.staged_secrets.length" class="small danger">в индексе {{ c.staged_secrets.join(", ") }}</div>
        </div>
        <button v-if="c.registered" class="small" disabled>Уже добавлен</button>
        <button v-else class="small primary" :disabled="!!busy" @click="add(c)">{{ busy === c.path ? "Добавляю…" : "Добавить" }}</button>
      </div>
    </section>
    <div v-if="note" class="small note" role="status">{{ note }}</div>

    <div v-if="!state.projects.length" class="empty">
      Проектов пока нет. Нажмите «Добавить» или скопируйте 10_Projects/_template.md в vault.
    </div>
    <div v-else class="proj-grid">
      <button v-for="p in state.projects" :key="p.id" class="card proj" @click="state.projectSheet = p.id">
        <div class="title">
          <b>{{ p.id }}</b>
          <span class="badge" :class="p.status">{{ p.status }}</span>
          <span v-if="p.sensitive" class="badge sensitive">мед. данные</span>
        </div>
        <div v-if="stack(p)" class="small muted">{{ stack(p) }}</div>
        <div class="small meta-row">
          <span>Открытых задач: <b>{{ p._open_tasks ?? 0 }}</b></span>
          <span v-if="p.last_touched" class="muted">· {{ p.last_touched }}</span>
        </div>
        <div class="chips">
          <span v-if="chip(p)" class="chip" :class="[chip(p)!.tone, { pulse: chip(p)!.pulse }]">{{ chip(p)!.text }}</span>
          <span v-if="pinOf(p)?.drift?.length" class="chip warn">⚠ заметка изменена</span>
        </div>
        <div v-if="p.error" class="small err">{{ p.error }}</div>
      </button>
    </div>
    </template>
  </div>
</template>

<style scoped>
h3 { margin: 4px 0; font-size: 16px; }
.head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.seg {
  display: inline-flex; gap: 4px; padding: 3px;
  background: var(--surface-2); border: 1px solid var(--line); border-radius: 10px;
}
.seg button { border: 0; background: transparent; box-shadow: none; border-radius: 7px; padding: 5px 11px; min-height: 32px; color: var(--muted); }
.seg button.on { background: var(--surface); color: var(--text); font-weight: 600; box-shadow: var(--shadow-sm); }
.row { display: flex; gap: 8px; }
.head button.on { border-color: var(--accent); color: var(--accent); }
.banner {
  display: flex; flex-wrap: wrap; align-items: center; gap: 10px; padding: 12px 14px; border-radius: 12px;
  background: color-mix(in srgb, var(--warn) 14%, var(--surface));
  border: 1px solid color-mix(in srgb, var(--warn) 38%, transparent);
}
.banner span { flex: 1; min-width: 180px; }

.spend-bar { gap: 6px; padding: 10px 14px; }
.spend-top { display: flex; justify-content: space-between; align-items: center; }
.bar { height: 6px; border-radius: 999px; background: var(--surface-2); overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--ai); border-radius: 999px; transition: width var(--motion); }

.picker { display: flex; flex-direction: column; gap: 6px; }
.cand { display: flex; align-items: center; gap: 10px; padding: 8px 0; border-top: 1px solid var(--line); }
.cand .body { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.cand button { flex: none; }
.note { padding: 8px 12px; border-radius: 10px; background: var(--surface-2); }

.proj-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 12px; }
.proj {
  display: flex; flex-direction: column; align-items: stretch; justify-content: flex-start;
  gap: 6px; text-align: left; width: 100%; font-weight: 400;
}
.proj:hover:not(:disabled) { border-color: var(--accent); transform: translateY(-1px); box-shadow: var(--shadow-md); }
.title { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.title b { font-size: 15.5px; margin-right: auto; }
.meta-row { display: flex; gap: 6px; flex-wrap: wrap; }
.badge.active { color: var(--ok); background: color-mix(in srgb, var(--ok) 13%, var(--surface-2)); border-color: color-mix(in srgb, var(--ok) 30%, transparent); }
.badge.paused { color: var(--warn); }
.badge.error, .err { color: var(--danger); }
.badge.sensitive { color: var(--danger); border-color: color-mix(in srgb, var(--danger) 35%, transparent); }
.chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 2px; }
.chips:empty { display: none; }
.chip { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; padding: 3px 10px; border-radius: 999px; background: var(--surface-2); }
.chip.ai { color: var(--ai); }
.chip.warn, .warn { color: var(--warn); }
.chip.danger, .danger { color: var(--danger); }
.chip.ok { color: var(--ok); }
.chip.muted { color: var(--muted); }
.chip.pulse::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--ai); animation: pulse 1.4s ease-in-out infinite; }
@keyframes pulse { 50% { opacity: 0.3; transform: scale(0.7); } }
@media (prefers-reduced-motion: reduce) { .chip.pulse::before { animation: none; } .proj:hover:not(:disabled) { transform: none; } }
</style>
