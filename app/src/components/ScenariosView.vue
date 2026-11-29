<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import type { Scenario } from "../lib/api";
import { deleteScenario, enableScenario, refreshHome, refreshScenarios, runScenario, saveScenario, scenarioPhrases, state } from "../lib/state";
import Icon from "./Icon.vue";

onMounted(() => {
  void refreshScenarios();
  if (!state.home && state.role === "owner") void refreshHome();
});

const isOwner = computed(() => state.role === "owner");
const deviceNames = computed(() => {
  const seen = new Set<string>();
  for (const item of state.home?.items ?? []) {
    if (item.exposed && item.name) seen.add(item.name);
  }
  return [...seen].sort((a, b) => a.localeCompare(b, "ru"));
});

const editing = ref("");
const deleting = ref("");
const deleteError = ref("");
const draft = reactive({ text: "", bare: false, error: "" });

function edit(s: Scenario) {
  editing.value = s.id;
  Object.assign(draft, { text: s.phrases.join(", "), bare: s.without_name, error: "" });
}
async function savePhrases(s: Scenario) {
  const phrases = draft.text.split(/[,;\n]/).map((p) => p.trim()).filter(Boolean);
  draft.error = await scenarioPhrases(s.id, phrases, draft.bare);
  if (!draft.error) editing.value = "";
}

async function confirmDelete(id: string) {
  deleteError.value = "";
  const err = await deleteScenario(id);
  if (err) deleteError.value = err;
  else deleting.value = "";
}

// ── Визуальный конструктор сценария ──────────────────────────────────────────
type BuilderStepKind = "on" | "off" | "tv" | "music" | "volume" | "timer" | "alarm" | "say" | "brief" | "ask";
interface BuilderStep {
  uid: number;
  kind: BuilderStepKind;
  value: string;
  extra: string;
}

const STEP_TYPES: { kind: BuilderStepKind; label: string }[] = [
  { kind: "on", label: "💡 Включить устройство дома" },
  { kind: "off", label: "🌑 Выключить устройство дома" },
  { kind: "tv", label: "📺 Телевизор Android TV" },
  { kind: "music", label: "🎵 Включить музыку" },
  { kind: "volume", label: "🔊 Громкость компьютера (%)" },
  { kind: "timer", label: "⏱ Поставить таймер" },
  { kind: "alarm", label: "⏰ Поставить будильник" },
  { kind: "say", label: "💬 Произнести фразу" },
  { kind: "brief", label: "☀️ Сводка дня (погода и дела)" },
  { kind: "ask", label: "🤖 Поручить агенту" },
];

let nextUid = 1;
const creating = ref(false);
const savingNew = ref(false);
const builder = reactive({
  name: "",
  phrases: "",
  schedule: "",
  without_name: false,
  newKind: "on" as BuilderStepKind,
  steps: [] as BuilderStep[],
  error: "",
});

function openBuilder() {
  creating.value = true;
  builder.name = "";
  builder.phrases = "";
  builder.schedule = "";
  builder.without_name = false;
  builder.error = "";
  builder.steps = [{ uid: nextUid++, kind: "say", value: "Готово", extra: "" }];
}

function addStep(kind: BuilderStepKind = builder.newKind) {
  const defaults: Record<BuilderStepKind, [string, string]> = {
    on: [deviceNames.value[0] ?? "", ""],
    off: [deviceNames.value[0] ?? "", ""],
    tv: ["power_off", ""],
    music: ["моя волна", "station"],
    volume: ["30", ""],
    timer: ["10m", ""],
    alarm: ["07:30", ""],
    say: ["С возвращением!", ""],
    brief: ["voice", ""],
    ask: ["Какие задачи открыты на сегодня?", ""],
  };
  const [value, extra] = defaults[kind];
  builder.steps.push({ uid: nextUid++, kind, value, extra });
}

function moveStep(idx: number, dir: -1 | 1) {
  const target = idx + dir;
  if (target < 0 || target >= builder.steps.length) return;
  const copy = [...builder.steps];
  [copy[idx], copy[target]] = [copy[target], copy[idx]];
  builder.steps = copy;
}

function removeStep(uid: number) {
  builder.steps = builder.steps.filter((s) => s.uid !== uid);
}

function serializeStep(s: BuilderStep): Record<string, unknown> {
  const v = s.value.trim();
  if (s.kind === "on" || s.kind === "off") {
    return s.extra.trim() ? { [s.kind]: { name: v, area: s.extra.trim() } } : { [s.kind]: v };
  }
  if (s.kind === "tv") {
    if (v === "power_on" || v === "power_off") return { tv: v };
    if (v === "app") return { tv: { action: "app", app: s.extra.trim() || "youtube" } };
    if (v === "youtube") return { tv: { action: "youtube", query: s.extra.trim() } };
    return { tv: v };
  }
  if (s.kind === "music") {
    return s.extra === "station" ? { music: { query: v, where: "station" } } : { music: v };
  }
  if (s.kind === "volume") {
    if (v === "mute" || v === "unmute") return { volume: v };
    const n = Number(v);
    return { volume: Number.isFinite(n) ? Math.round(n) : v };
  }
  if (s.kind === "brief") {
    return s.value === "send" ? { brief: { send: true } } : { brief: true };
  }
  return { [s.kind]: v };
}

async function submitBuilder() {
  builder.error = "";
  const phrases = builder.phrases.split(/[,;\n]/).map((p) => p.trim()).filter(Boolean);
  if (!builder.name.trim()) {
    builder.error = "Укажите короткое название сценария.";
    return;
  }
  if (!phrases.length && !builder.schedule.trim()) {
    builder.error = "Добавьте хотя бы одну фразу запуска или расписание по времени.";
    return;
  }
  if (!builder.steps.length) {
    builder.error = "Добавьте хотя бы один шаг.";
    return;
  }
  savingNew.value = true;
  const err = await saveScenario({
    name: builder.name.trim(),
    phrases,
    schedule: builder.schedule.trim(),
    without_name: builder.without_name,
    steps: builder.steps.map(serializeStep),
  });
  savingNew.value = false;
  if (err) builder.error = err;
  else creating.value = false;
}

const assistant = () => state.report?.name ?? state.assistant ?? "Джарвис";

const triggers = (s: Scenario): string =>
  [s.phrases.map((p) => `«${p}»`).join(", "), s.schedule].filter(Boolean).join(" · ");
</script>

<template>
  <div class="page scroll">
    <div class="head">
      <h3>Сценарии</h3>
      <div class="head-actions">
        <button v-if="isOwner && !creating" class="small primary" @click="openBuilder">
          <Icon name="plus" :size="15" />
          <span>Создать</span>
        </button>
        <button class="small" @click="refreshScenarios">
          <Icon name="refresh" :size="15" />
          <span>Обновить</span>
        </button>
      </div>
    </div>

    <datalist id="home-devices-list">
      <option v-for="d in deviceNames" :key="d" :value="d"></option>
    </datalist>

    <!-- Конструктор нового сценария -->
    <form v-if="creating && isOwner" class="card builder" @submit.prevent="submitBuilder">
      <div class="title">
        <b>Новый сценарий</b>
        <span class="small muted">сохранится в 50_Scenarios/</span>
      </div>

      <div class="grid2">
        <label class="field">
          <span class="small muted">Название</span>
          <input v-model="builder.name" placeholder="Кино вечером" maxlength="60" />
        </label>
        <label class="field">
          <span class="small muted">По времени (необязательно)</span>
          <input v-model="builder.schedule" placeholder="пн-пт 07:30 или 23:00" />
        </label>
      </div>

      <label class="field">
        <span class="small muted">Фразы запуска через запятую («{{ assistant() }}, …»)</span>
        <input v-model="builder.phrases" placeholder="пора смотреть кино, включи режим кино" />
      </label>

      <label class="check small">
        <input v-model="builder.without_name" type="checkbox" />
        <span>Срабатывать и без обращения по имени (фразы от двух слов)</span>
      </label>

      <div class="steps-editor">
        <div class="small muted">Шаги по порядку ({{ builder.steps.length }})</div>
        <div v-for="(step, idx) in builder.steps" :key="step.uid" class="step-row">
          <span class="step-num">{{ idx + 1 }}.</span>
          <select v-model="step.kind" class="step-kind">
            <option v-for="t in STEP_TYPES" :key="t.kind" :value="t.kind">{{ t.label }}</option>
          </select>

          <template v-if="step.kind === 'on' || step.kind === 'off'">
            <input v-model="step.value" list="home-devices-list" placeholder="Устройство (Торшер, Свет)" />
            <input v-model="step.extra" class="step-extra" placeholder="Комната (необяз.)" />
          </template>
          <template v-else-if="step.kind === 'tv'">
            <select v-model="step.value">
              <option value="power_off">Выключить ТВ</option>
              <option value="power_on">Включить ТВ</option>
              <option value="app">Открыть приложение</option>
              <option value="youtube">Найти на YouTube</option>
            </select>
            <input
              v-if="step.value === 'app'"
              v-model="step.extra"
              placeholder="youtube, kinopoisk, wink…"
            />
            <input
              v-else-if="step.value === 'youtube'"
              v-model="step.extra"
              placeholder="Запрос на YouTube (камин 4k)"
            />
          </template>
          <template v-else-if="step.kind === 'music'">
            <input v-model="step.value" placeholder="Что включить (моя волна, джаз)" />
            <select v-model="step.extra" class="step-extra">
              <option value="station">на Станции</option>
              <option value="pc">на ПК</option>
            </select>
          </template>
          <template v-else-if="step.kind === 'volume'">
            <input v-model="step.value" placeholder="0–100 или mute" />
          </template>
          <template v-else-if="step.kind === 'timer'">
            <input v-model="step.value" placeholder="10m, 45m, 1h" />
          </template>
          <template v-else-if="step.kind === 'alarm'">
            <input v-model="step.value" placeholder="07:00" />
          </template>
          <template v-else-if="step.kind === 'brief'">
            <select v-model="step.value">
              <option value="voice">Только озвучить</option>
              <option value="send">Озвучить и прислать в Telegram</option>
            </select>
          </template>
          <template v-else>
            <input v-model="step.value" :placeholder="step.kind === 'say' ? 'Фраза для озвучки' : 'Поручение агенту'" />
          </template>

          <div class="step-btns">
            <button type="button" class="small icon-only" :disabled="idx === 0" title="Выше" @click="moveStep(idx, -1)">↑</button>
            <button type="button" class="small icon-only" :disabled="idx === builder.steps.length - 1" title="Ниже" @click="moveStep(idx, 1)">↓</button>
            <button type="button" class="small icon-only" title="Убрать шаг" @click="removeStep(step.uid)">
              <Icon name="close" :size="13" />
            </button>
          </div>
        </div>

        <div class="add-step-bar">
          <select v-model="builder.newKind">
            <option v-for="t in STEP_TYPES" :key="t.kind" :value="t.kind">{{ t.label }}</option>
          </select>
          <button type="button" class="small" @click="addStep()">
            <Icon name="plus" :size="14" />
            <span>Добавить шаг</span>
          </button>
        </div>
      </div>

      <div v-if="builder.error" class="small err">{{ builder.error }}</div>
      <div class="actions">
        <button class="primary small" :disabled="savingNew">{{ savingNew ? "Сохраняю…" : "Сохранить сценарий" }}</button>
        <button type="button" class="small" @click="creating = false">Отмена</button>
      </div>
    </form>

    <div v-if="deleteError" class="small err">{{ deleteError }}</div>

    <div v-if="!state.scenarios.length && !creating" class="empty">
      Сценариев пока нет. Нажмите «Создать» выше или попросите ассистента: «когда я говорю „спокойной ночи“ —
      выключи свет и поставь будильник на семь».
    </div>
    <div v-for="s in state.scenarios" :key="s.id" class="card scene-card" :class="{ off: !s.enabled }">
      <div class="title">
        <b>{{ s.id }}</b>
        <span v-if="s.error" class="badge err-b">ошибка</span>
        <span v-else-if="!s.enabled" class="badge">выключен</span>
        <span v-else class="badge ok-b">активен</span>
        <span v-if="s.without_name && !s.error" class="badge" title="Срабатывает и без обращения по имени">без имени</span>
      </div>
      <div v-if="triggers(s) && editing !== s.id" class="small muted">{{ triggers(s) }}</div>
      <form v-if="editing === s.id && isOwner" class="phrases" @submit.prevent="savePhrases(s)">
        <label class="small muted" :for="`ph-${s.id}`">Фразы запуска через запятую: «{{ assistant() }}, …»</label>
        <input :id="`ph-${s.id}`" v-model="draft.text" placeholder="я дома, я пришёл" />
        <label class="check small">
          <input v-model="draft.bare" type="checkbox" />
          <span>Срабатывать и без обращения по имени (фразы от двух слов)</span>
        </label>
        <div v-if="draft.error" class="small err">{{ draft.error }}</div>
        <div class="actions">
          <button class="small primary">Сохранить фразы</button>
          <button type="button" class="small" @click="editing = ''">Отмена</button>
        </div>
      </form>
      <div v-if="s.error" class="small err">{{ s.error }}</div>
      <ol v-if="s.steps.length" class="steps small">
        <li v-for="(step, i) in s.steps" :key="i">{{ step }}</li>
      </ol>
      <div v-if="state.scenarioSaid?.id === s.id" class="said small" role="status">{{ state.scenarioSaid.text }}</div>
      <div class="actions">
        <button
          class="small primary"
          :disabled="!!s.error || !s.enabled || state.scenarioRunning === s.id"
          @click="runScenario(s.id)"
        >
          <Icon name="play" :size="13" />
          <span>{{ state.scenarioRunning === s.id ? "Выполняю…" : "Запустить" }}</span>
        </button>
        <template v-if="isOwner">
          <button v-if="editing !== s.id" class="small" @click="edit(s)">Фразы</button>
          <button class="small" @click="enableScenario(s.id, !s.enabled)">
            {{ s.enabled ? "Выключить" : "Включить" }}
          </button>
          <template v-if="deleting === s.id">
            <button class="small danger" @click="confirmDelete(s.id)">Точно удалить?</button>
            <button class="small" @click="deleting = ''">Отмена</button>
          </template>
          <button v-else class="small muted" title="Удалить сценарий" @click="deleting = s.id">
            <Icon name="trash" :size="14" />
          </button>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
h3 { margin: 4px 0; font-size: 16px; }
.head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.head-actions { display: flex; gap: 8px; align-items: center; }
.builder { display: flex; flex-direction: column; gap: 10px; border-color: color-mix(in srgb, var(--accent) 38%, var(--line)); }
.grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; }
.field { display: flex; flex-direction: column; gap: 4px; }
.steps-editor { display: flex; flex-direction: column; gap: 8px; padding-top: 4px; border-top: 1px dashed var(--line); }
.step-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; background: var(--surface-2); padding: 8px; border-radius: 10px; }
.step-num { font-weight: 600; color: var(--muted); min-width: 18px; font-size: 13px; }
.step-kind { min-width: 190px; }
.step-row input { flex: 1 1 160px; min-width: 130px; }
.step-extra { max-width: 170px; }
.step-btns { display: flex; gap: 4px; margin-left: auto; }
.icon-only { min-width: 32px; min-height: 32px; padding: 4px 8px; }
.add-step-bar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.add-step-bar select, .step-row select {
  font: inherit; font-size: 13.5px; color: inherit; background: var(--surface);
  border: 1px solid var(--line); border-radius: 10px; padding: 7px 10px; min-height: 36px;
}
.scene-card { display: flex; flex-direction: column; gap: 6px; }
.title { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.title b { font-size: 15.5px; margin-right: auto; }
.card.off .title b, .card.off .steps { color: var(--muted); }
.ok-b { color: var(--ok); background: color-mix(in srgb, var(--ok) 13%, var(--surface-2)); border-color: color-mix(in srgb, var(--ok) 30%, transparent); }
.err-b { color: var(--danger); background: color-mix(in srgb, var(--danger) 13%, var(--surface-2)); }
.steps { margin: 4px 0 0; padding-left: 22px; display: flex; flex-direction: column; gap: 3px; }
.steps li { overflow-wrap: anywhere; }
.said { margin-top: 4px; padding: 8px 10px; border-radius: 9px; background: var(--surface-2); }
.actions { display: flex; gap: 8px; margin-top: 6px; flex-wrap: wrap; align-items: center; }
.err { color: var(--danger); }
.phrases { display: flex; flex-direction: column; gap: 8px; margin-top: 4px; }
.check { display: flex; align-items: center; gap: 10px; min-height: 40px; cursor: pointer; }
</style>
