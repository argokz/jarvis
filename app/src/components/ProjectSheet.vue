<script setup lang="ts">
/**
 * Карточка проекта: новая задача для Claude Code, прошлые запуски и закреплённые настройки запуска
 * (тесты, сборка, как отправлять). Запуск всегда берёт закреплённое, а не заметку из vault: если заметка
 * разошлась — показываем старое и новое дословно и ждём «Принять».
 */
import { computed, reactive, ref, watch } from "vue";
import type { ShipMode } from "../lib/api";
import {
  busyRun, checkPending, costText, driftAction, money, pinOf, projectRuns, SHIP_LABEL, stateLabel, stateTone,
} from "../lib/code";
import { time } from "../lib/format";
import { useSheet } from "../lib/sheet";
import { checkTests, loadProjectRuns, openRun, patchProject, startRun, state } from "../lib/state";

const MODES: ShipMode[] = ["commit", "push", "pr"];
const BUDGETS = [0.5, 1, 2, 5];

const project = computed(() => state.projects.find((p) => p.id === state.projectSheet));
const pin = computed(() => pinOf(project.value)); // undefined — проект не подключён к запускам
const runs = computed(() => projectRuns(state.runs, state.projectSheet));
// занят только идущим запуском: ждущий решения новую задачу не блокирует (ядро тоже), устаревший active_run — тоже
const running = computed(() => busyRun(runs.value, state.runs, pin.value?.active_run));
const budgets = computed(() => BUDGETS.filter((b) => b <= (state.code?.max_budget ?? 5)));
const check = computed(() => state.checks[state.projectSheet]);
const checking = computed(() => checkPending(check.value));
const canRun = computed(() => !!pin.value?.pinned && !project.value?.sensitive && state.code?.available !== false);

const task = ref("");
const budget = ref(2);
const note = ref("");
const busy = ref(false);
const form = reactive({ ship: "commit" as ShipMode, test_cmd: "", build_cmd: "", deps: [] as string[], dep: "", allow: false });
const setNote = ref("");
const sheetEl = ref<HTMLElement>();

function resetForm() {
  const c = pin.value;
  Object.assign(form, {
    ship: c?.ship ?? "commit", test_cmd: c?.test_cmd ?? "", build_cmd: c?.build_cmd ?? "",
    deps: [...(c?.deps_links ?? [])], dep: "", allow: !!c?.allow_tracked_secrets,
  });
}
// закреплённое сменилось (сохранили здесь или на другом устройстве) — форма показывает новое
watch(() => pin.value?.pin_hash, resetForm, { immediate: true });
watch(
  () => state.projectSheet,
  (id) => {
    task.value = "";
    note.value = "";
    setNote.value = "";
    budget.value = state.code?.default_budget ?? 2;
    if (id) void loadProjectRuns(id);
  },
  { immediate: true },
);

const changes = computed(() => {
  const c = pin.value;
  if (!c) return {};
  const out: Record<string, unknown> = {};
  if (form.ship !== c.ship) out.ship = form.ship;
  if (form.test_cmd.trim() !== (c.test_cmd ?? "")) out.test_cmd = form.test_cmd.trim();
  if (form.build_cmd.trim() !== (c.build_cmd ?? "")) out.build_cmd = form.build_cmd.trim();
  if (JSON.stringify(form.deps) !== JSON.stringify(c.deps_links ?? [])) out.deps_links = form.deps;
  if (form.allow !== !!c.allow_tracked_secrets) out.allow_tracked_secrets = form.allow;
  return out;
});
const dirty = computed(() => Object.keys(changes.value).length > 0);

const close = () => (state.projectSheet = "");
// карточка запуска открыта поверх — Esc и Tab её; недописанная задача Esc не теряется
useSheet(sheetEl, { close, top: () => !state.runSheet, drafts: () => [task.value] });
const shown = (v: unknown) => (typeof v === "string" ? v || "(пусто)" : JSON.stringify(v));

async function start() {
  if (running.value) return openRun(running.value.id);
  const text = task.value.trim();
  if (!text) return;
  busy.value = true;
  note.value = "";
  try {
    const error = await startRun(state.projectSheet, text, budget.value);
    if (error) note.value = `❌ ${error}`;
    else task.value = "";
  } finally {
    busy.value = false;
  }
}

async function save(fields: Record<string, unknown>, done: string) {
  if (!pin.value) return;
  busy.value = true;
  setNote.value = "";
  try {
    const error = await patchProject(state.projectSheet, fields, pin.value.pin_hash);
    setNote.value = error ? `❌ ${error}` : `✅ ${done}`;
  } finally {
    busy.value = false;
  }
}
const addDep = () => {
  const d = form.dep.trim();
  if (d && !form.deps.includes(d)) form.deps.push(d);
  form.dep = "";
};
async function tests() {
  setNote.value = "";
  const error = await checkTests(state.projectSheet);
  if (error) setNote.value = `❌ ${error}`;
}
</script>

<template>
  <div class="veil" :inert="!!state.runSheet" @click.self="close">
    <section ref="sheetEl" class="sheet scroll" role="dialog" aria-modal="true" :aria-label="`Проект ${state.projectSheet}`" tabindex="-1">
      <header>
        <span class="icon" aria-hidden="true">📁</span>
        <div class="title">
          <b>{{ state.projectSheet }}</b>
          <span class="small muted">{{ [project?.status, pin?.visibility === "public" ? "публичный" : pin?.visibility].filter(Boolean).join(" · ") }}</span>
        </div>
        <button class="close" aria-label="Закрыть" @click="close">✕</button>
      </header>

      <div v-if="!project" class="small muted">Проекта больше нет в реестре.</div>
      <div v-else-if="project.sensitive" class="block small muted">
        В проекте реальные данные: запуски Claude Code для него выключены.
      </div>
      <div v-else-if="!pin" class="block small muted">
        Проект ещё не подключён к запускам: нажмите «+ Добавить» в списке проектов и выберите его папку.
      </div>

      <template v-else>
        <form class="block" @submit.prevent="start">
          <b>Новая задача</b>
          <textarea
            v-model="task" rows="4" maxlength="4000" :disabled="!!running"
            placeholder="Что сделать в коде: например, «добавь тест на пустой список и почини падение»" aria-label="Задача для Claude Code"
          ></textarea>
          <div class="pills" role="radiogroup" aria-label="Потолок трат">
            <button
              v-for="b in budgets" :key="b" type="button" class="pill" role="radio" :aria-checked="budget === b"
              :class="{ on: budget === b }" @click="budget = b"
            >
              до {{ money(b) }}
            </button>
          </div>
          <span class="small muted">
            Работа идёт в отдельной копии на новой ветке от {{ pin.default_branch ? `origin/${pin.default_branch}` : "основной ветки" }}
            — незакоммиченные правки в вашей папке в неё не попадут. Коммит и push — только после вашего «да».
          </span>
          <div v-for="b in pin.blocked" :key="b" class="small danger">⛔ {{ b }}</div>
          <button v-if="running" type="submit" class="primary">Уже идёт — открыть</button>
          <button v-else class="primary" :disabled="busy || !task.trim() || !canRun">Запустить</button>
          <div v-if="state.code && !state.code.available" class="small muted">Запуски выключены: {{ state.code.reason }}</div>
          <div v-if="note" class="small note" role="status">{{ note }}</div>
        </form>

        <div class="block">
          <b>Запуски</b>
          <div v-if="!runs.length" class="small muted">Пока не было.</div>
          <button v-for="r in runs" :key="r.id" class="runrow" @click="openRun(r.id)">
            <span class="badge" :class="stateTone(r.state)">{{ stateLabel(r.state) }}</span>
            <span class="rtask">{{ r.task }}</span>
            <span class="small muted rmeta">{{ time(r.started) }} · {{ costText(r, true) }}</span>
          </button>
        </div>

        <div v-if="pin.drift.length" class="block driftbox">
          <b>⚠ Заметка в vault изменена</b>
          <span class="small muted">Запуски берут закреплённое. Примите новое значение, если правку делали вы.</span>
          <div v-for="d in pin.drift" :key="d.field" class="drift">
            <div class="small"><b>{{ d.field }}</b></div>
            <div class="mono old">было: {{ shown(d.pinned) }}</div>
            <div class="mono new">в заметке: {{ shown(d.note) }}</div>
            <button v-if="driftAction(d.field).accept" class="small" :disabled="busy" @click="save({ [d.field]: d.note }, `Принято: ${d.field}`)">
              Принять
            </button>
            <div v-else class="small muted">🔒 {{ driftAction(d.field).hint }}</div>
          </div>
        </div>

        <form class="block" @submit.prevent="save(changes, 'Сохранено')">
          <b>Настройки запуска</b>
          <div class="small muted">
            <div v-if="pin.path">Папка: <code>{{ pin.path }}</code></div>
            <div>База: <code>{{ pin.default_branch ? `origin/${pin.default_branch}` : "—" }}</code></div>
          </div>
          <span class="small muted">Как отправлять готовое</span>
          <div class="seg" role="radiogroup" aria-label="Как отправлять">
            <button
              v-for="m in MODES" :key="m" type="button" role="radio" :aria-checked="form.ship === m" :class="{ on: form.ship === m }"
              :disabled="m !== 'commit' && !pin.can_push" @click="form.ship = m"
            >
              {{ SHIP_LABEL[m] }}
            </button>
          </div>
          <span v-if="!pin.can_push" class="small muted">Прав на push в этот репозиторий нет — только локальный коммит.</span>
          <label class="field">
            <span class="small muted">Команда тестов</span>
            <input v-model="form.test_cmd" class="mono" spellcheck="false" autocapitalize="off" placeholder="например: .venv/bin/python -m pytest -q" />
          </label>
          <label class="field">
            <span class="small muted">Команда сборки</span>
            <input v-model="form.build_cmd" class="mono" spellcheck="false" autocapitalize="off" placeholder="необязательно" />
          </label>
          <span class="small muted">Зависимости из вашей папки (только чтение)</span>
          <div class="chips">
            <span v-for="d in form.deps" :key="d" class="chip mono">
              {{ d }} <button type="button" :aria-label="`Убрать ${d}`" @click="form.deps = form.deps.filter((x) => x !== d)">✕</button>
            </span>
          </div>
          <div class="row">
            <input v-model="form.dep" class="mono" placeholder=".venv или app/node_modules" aria-label="Новая зависимость" @keydown.enter.prevent="addDep" />
            <button type="button" :disabled="!form.dep.trim()" @click="addDep">Добавить</button>
          </div>
          <label v-if="pin.blocked.length || pin.allow_tracked_secrets" class="check">
            <input v-model="form.allow" type="checkbox" />
            <span class="small">Запускать, хотя в коммите базы есть файлы с секретами</span>
          </label>
          <div class="row">
            <button class="primary" :disabled="busy || !dirty">Сохранить</button>
            <button type="button" :disabled="!pin.test_cmd || checking" @click="tests">
              {{ checking ? "Тесты идут…" : "Проверить тесты" }}
            </button>
          </div>
          <span class="small muted">«Проверить тесты» гоняет закреплённую команду в песочнице без модели — бесплатно.</span>
          <div v-if="check?.lost && check.ok === null" class="small warn" role="status">
            Результат проверки не пришёл: связь прерывалась или ядро молчит слишком долго. Проверьте ещё раз.
          </div>
          <div v-else-if="check && check.ok !== null" class="small" :class="check.ok ? 'okc' : 'danger'">
            {{ check.ok ? "✓ Тесты прошли" : "✗ Тесты не прошли" }}
            <pre v-if="check.tail" class="tail">{{ check.tail }}</pre>
          </div>
          <div v-if="setNote" class="small note" role="status">{{ setNote }}</div>
        </form>
      </template>
    </section>
  </div>
</template>

<style scoped>
.veil { position: fixed; inset: 0; z-index: 20; background: rgba(0, 0, 0, .55); display: flex; align-items: flex-end; justify-content: center; }
.sheet {
  width: 100%; max-width: 520px; max-height: 88dvh; outline: none;
  background: var(--surface); border: 1px solid var(--line); border-radius: 20px 20px 0 0;
  padding: 14px 16px calc(18px + env(safe-area-inset-bottom));
  display: flex; flex-direction: column; gap: 14px;
  animation: rise var(--motion);
}
@keyframes rise { from { transform: translateY(24px); opacity: 0; } }
@media (min-width: 700px) {
  .veil { align-items: center; }
  .sheet { border-radius: 20px; }
}
@media (prefers-reduced-motion: reduce) { .sheet { animation: none; } }
header { display: flex; align-items: center; gap: 12px; }
header .icon { font-size: 28px; }
.title { flex: 1; min-width: 0; display: flex; flex-direction: column; overflow-wrap: anywhere; }
.close { min-width: 44px; min-height: 44px; border-radius: 50%; padding: 0; }
.block { display: flex; flex-direction: column; gap: 8px; padding-top: 12px; border-top: 1px solid var(--line); min-width: 0; }
.block > button { align-self: flex-start; }
textarea { resize: vertical; }
.pills { display: flex; gap: 8px; flex-wrap: wrap; }
.pill { border-radius: 999px; min-height: 44px; padding: 0 16px; }
.pill.on, .seg button.on { border-color: var(--accent); background: var(--surface-2); color: var(--accent); font-weight: 600; }
.seg { display: flex; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
.seg button { flex: 1; border: 0; border-radius: 0; min-height: 44px; padding: 0 6px; }
.seg button + button { border-left: 1px solid var(--line); }
.runrow {
  display: grid; grid-template-columns: auto 1fr; gap: 2px 8px; align-items: center; text-align: left;
  min-height: 52px; padding: 8px 10px;
}
.rtask { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rmeta { grid-column: 1 / -1; }
.badge.ai { color: var(--ai); }
.badge.warn { color: var(--warn); }
.badge.danger { color: var(--danger); }
.badge.ok { color: var(--ok); }
.danger { color: var(--danger); }
.okc { color: var(--ok); }
.warn { color: var(--warn); }
.driftbox { border: 1px solid var(--warn); border-radius: 12px; padding: 12px; }
.drift { display: flex; flex-direction: column; gap: 4px; padding-top: 6px; }
.drift button { align-self: flex-start; min-height: 44px; }
.mono { font-family: ui-monospace, monospace; font-size: 13px; overflow-wrap: anywhere; }
.old { color: var(--muted); }
.new { color: var(--warn); }
code { overflow-wrap: anywhere; }
.field { display: flex; flex-direction: column; gap: 4px; }
.row { display: flex; gap: 8px; flex-wrap: wrap; }
.row input { flex: 1; min-width: 140px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chips:empty { display: none; }
.chip { display: inline-flex; align-items: center; gap: 4px; padding: 2px 4px 2px 10px; border-radius: 999px; background: var(--surface-2); }
.chip button { border: 0; background: none; padding: 6px 8px; min-width: 36px; min-height: 36px; }
.check { display: flex; align-items: center; gap: 8px; min-height: 44px; cursor: pointer; }
.check input { width: 20px; height: 20px; flex: none; }
.tail { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; background: var(--surface-2); padding: 8px; border-radius: 8px; max-height: 200px; overflow: auto; margin: 6px 0 0; color: var(--text); }
.note { padding: 8px 10px; border-radius: 10px; background: var(--surface-2); }
button { min-height: 44px; }
</style>
