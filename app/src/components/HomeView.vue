<script setup lang="ts">
/**
 * Вкладка «Дом». Сверху — итоги и сценарии, быстрый поиск, ниже полоса «Сейчас · Все · комнаты».
 * «Сейчас» показывает только включённое и то, что не на связи; «Все» — дом по комнатам.
 */
import { computed, onMounted, reactive, ref, watch } from "vue";
import type { HomeItem, HomeReport } from "../lib/api";
import { desktop } from "../lib/desktop";
import { groupHome, iconOf, layoutRooms, nowView, type PillKind, pillOf, quiet, reading } from "../lib/home";
import { api, flowAnswer, flowClose, flowOpen, homeAct, homeReload, refreshHome, refreshScenarios, state } from "../lib/state";
import DeviceTile from "./DeviceTile.vue";
import HomeSummary from "./HomeSummary.vue";
import Icon from "./Icon.vue";
import NowView from "./NowView.vue";

onMounted(() => {
  void refreshHome();
  void refreshScenarios();
});

const NOW = "\u0000now";
const ALL = "";
const NONE = "\u0000none";
const tab = (name: string) => name || NONE;
const VIEW_KEY = "jarvis.home.view";
function remembered(): string {
  try {
    return localStorage.getItem(VIEW_KEY) === "all" ? ALL : NOW;
  } catch {
    return NOW;
  }
}

const showSecondary = ref(false);
const adding = ref(false);
const query = ref("");
const only = ref<PillKind | "">("");
const room = ref(remembered());

const matchesQuery = (i: HomeItem, q: string): boolean => {
  const hay = [i.name, i.area, i.device, ...(i.aliases ?? [])].join(" ").toLowerCase();
  return hay.includes(q);
};

const rooms = computed(() => {
  const items = state.home?.items ?? [];
  const q = query.value.trim().toLowerCase();
  const base = only.value ? quiet(items).filter((i) => pillOf(i) === only.value) : items;
  const shown = q ? base.filter((i) => matchesQuery(i, q)) : base;
  return layoutRooms(groupHome(shown, showSecondary.value || !!q));
});
const visible = computed(() => {
  if (query.value.trim()) return rooms.value;
  return room.value === ALL ? rooms.value : rooms.value.filter((r) => tab(r.name) === room.value);
});
const hidden = computed(() => (state.home?.items ?? []).filter((i) => i.secondary).length);
const busyNow = computed(() => {
  const now = nowView(state.home?.items ?? []);
  return now.active.length + now.offline.length + now.busy.length;
});

function show(view: string) {
  room.value = view;
  query.value = "";
  if (view === NOW || view === ALL) {
    try {
      localStorage.setItem(VIEW_KEY, view === ALL ? "all" : "now");
    } catch {
      /* не критично */
    }
  }
}
watch(only, (kind) => {
  if (kind && room.value === NOW) room.value = ALL;
});

const opened = computed(() => state.home?.items.find((i) => i.entity_id === state.sheet));
watch(
  () => [opened.value?.entity_id, opened.value?.area] as const,
  ([id, area], [wasId, wasArea]) => {
    if (id && id === wasId && area !== undefined && wasArea !== undefined && area !== wasArea && room.value === tab(wasArea)) {
      room.value = tab(area);
    }
  },
);
watch(rooms, (list) => {
  if (!query.value.trim() && room.value !== NOW && room.value !== ALL && !list.some((r) => tab(r.name) === room.value)) {
    room.value = ALL;
  }
});
const lightsOff = (list: HomeItem[]) => list.forEach((i) => void homeAct(i, "off"));

// --- объявления на колонки, отчёт, отмена и снимок сцены ---
const showBroadcast = ref(false);
const broadcastText = ref("");
const homeNote = ref("");
const homeReport = ref<HomeReport | null>(null);
const showReport = ref(false);
const capturingRoom = ref<string | null>(null);
const captureName = ref("");
const capturePhrase = ref("");

async function sendBroadcast() {
  const txt = broadcastText.value.trim();
  if (!txt) return;
  homeNote.value = "";
  try {
    const r = await api.homeBroadcast(txt);
    broadcastText.value = "";
    showBroadcast.value = false;
    homeNote.value = r.count ? `📢 Произнесено на колонках (${r.speakers.join(", ")})` : "📢 Отправлено голосовым клиентам";
  } catch (e) {
    state.homeError = e instanceof Error ? e.message : String(e);
  }
}

async function toggleReport() {
  showReport.value = !showReport.value;
  if (showReport.value) {
    try {
      homeReport.value = await api.homeReport();
    } catch (e) {
      state.homeError = e instanceof Error ? e.message : String(e);
      showReport.value = false;
    }
  }
}

async function undoLast() {
  homeNote.value = "";
  try {
    const r = await api.homeUndo();
    homeNote.value = `↩ Возвращено: ${r.name}`;
    await refreshHome();
  } catch (e) {
    state.homeError = e instanceof Error ? e.message : String(e);
  }
}

function startCapture(roomName: string) {
  capturingRoom.value = roomName;
  captureName.value = roomName ? `${roomName} вечер` : "Вечер дома";
  capturePhrase.value = roomName ? `включи уют в ${roomName.toLowerCase()}` : "сцена вечер";
}

async function saveCapturedScene() {
  if (capturingRoom.value === null || !captureName.value.trim()) return;
  try {
    const phrases = capturePhrase.value.split(/[,;]/).map((s) => s.trim()).filter(Boolean);
    const r = await api.homeCaptureScene(captureName.value.trim(), capturingRoom.value, phrases);
    capturingRoom.value = null;
    homeNote.value = `✨ Сцена сохранена (${r.steps_count} шаг.)`;
    await refreshScenarios();
  } catch (e) {
    state.homeError = e instanceof Error ? e.message : String(e);
  }
}

// --- мастер добавления ---
const answers = reactive<Record<string, unknown>>({});
watch(
  () => state.flow,
  (step) => {
    for (const key of Object.keys(answers)) delete answers[key];
    for (const f of step?.fields ?? []) answers[f.name] = f.default ?? (f.kind === "boolean" ? false : "");
  },
);
function submit() {
  const data: Record<string, unknown> = {};
  for (const f of state.flow?.fields ?? []) {
    const v = answers[f.name];
    if (v === "" || v === null || v === undefined) continue;
    data[f.name] = f.kind === "number" ? Number(v) : v;
  }
  void flowAnswer(data);
}
</script>

<template>
  <div class="page scroll home">
    <div class="head">
      <div class="head-left">
        <h3>Дом</h3>
        <span v-if="!state.homeFresh && state.home" class="badge">обновляю…</span>
      </div>
      <div class="actions">
        <div v-if="state.home" class="search-box">
          <Icon name="search" :size="15" />
          <input v-model="query" class="q" placeholder="Поиск устройства…" aria-label="Поиск устройства" />
          <button v-if="query" type="button" class="ghost clear-btn" aria-label="Очистить поиск" @click="query = ''">
            <Icon name="close" :size="14" />
          </button>
        </div>
        <button v-if="state.role !== 'simple' && state.home" class="small" :class="{ on: showBroadcast }" @click="showBroadcast = !showBroadcast">
          📢 Объявить
        </button>
        <button v-if="state.role !== 'simple' && state.home" class="small" :class="{ on: showReport }" @click="toggleReport">
          📊 Сводка
        </button>
        <button v-if="state.role !== 'simple' && state.home" class="small" title="Отменить последнюю команду" @click="undoLast">
          ↩ Отменить
        </button>
        <button v-if="state.role === 'owner'" class="small" :class="{ on: adding }" :aria-expanded="adding" @click="adding = !adding">
          <Icon name="plus" :size="15" />
          <span>Устройство</span>
        </button>
        <button class="small icon-btn" aria-label="Обновить" title="Обновить" @click="refreshHome">
          <Icon name="refresh" :size="16" />
        </button>
      </div>
    </div>

    <div v-if="state.homeError" class="card err small" role="alert" @click="state.homeError = ''">{{ state.homeError }}</div>
    <div v-if="homeNote" class="card ok-note small" role="status" @click="homeNote = ''">{{ homeNote }}</div>

    <form v-if="showBroadcast" class="card quick-bar" @submit.prevent="sendBroadcast">
      <b>📢 Объявление на все колонки</b>
      <div class="quick-row">
        <input v-model="broadcastText" placeholder="Ужин готов! / Всем к столу" />
        <button type="button" class="small" @click="broadcastText = 'Всем к столу!'">К столу</button>
        <button class="small primary" :disabled="!broadcastText.trim()">Сказать</button>
      </div>
    </form>

    <div v-if="showReport && homeReport" class="card report-card">
      <div class="head">
        <b>📊 Сводка по дому</b>
        <span v-if="homeReport.power_w !== null" class="badge">⚡ {{ homeReport.power_w }} Вт</span>
      </div>
      <div class="small">{{ homeReport.text }}</div>
    </div>

    <form v-if="capturingRoom !== null" class="card quick-bar" @submit.prevent="saveCapturedScene">
      <b>📸 Сохранить текущее состояние {{ capturingRoom ? `комнаты «${capturingRoom}»` : "дома" }} как сцену</b>
      <div class="quick-row">
        <input v-model="captureName" placeholder="Название сцены (Кино)" required />
        <input v-model="capturePhrase" placeholder="Голосовая фраза запуска" />
        <button class="small primary">Сохранить</button>
        <button type="button" class="small" @click="capturingRoom = null">Отмена</button>
      </div>
    </form>
    <div v-if="!state.home && !state.homeError" class="empty">Загружаю устройства…</div>

    <template v-if="state.home">
      <HomeSummary v-model="only" filterable />

      <div v-if="!query.trim()" class="strip" role="tablist" aria-label="Что показывать">
        <button class="pill" :class="{ active: room === NOW }" role="tab" :aria-selected="room === NOW" @click="show(NOW)">
          Сейчас <span v-if="busyNow" class="count">{{ busyNow }}</span>
        </button>
        <button class="pill" :class="{ active: room === ALL }" role="tab" :aria-selected="room === ALL" @click="show(ALL)">Все</button>
        <button
          v-for="r in rooms" :key="tab(r.name)" class="pill" :class="{ active: room === tab(r.name) }"
          role="tab" :aria-selected="room === tab(r.name)" @click="show(tab(r.name))"
        >
          {{ r.name || "Без комнаты" }}
        </button>
      </div>

      <div v-if="state.flow" class="card flow">
        <b>{{ state.flowTitle || state.flow.title }}</b>
        <div v-if="state.flow.title && state.flow.title !== state.flowTitle" class="small muted">{{ state.flow.title }}</div>
        <div v-if="state.flow.text" class="small pre">{{ state.flow.text }}</div>
        <div v-for="e in state.flow.errors" :key="e" class="small err">{{ e }}</div>
        <form v-if="state.flow.type === 'form'" class="fields" @submit.prevent="submit">
          <label v-for="f in state.flow.fields" :key="f.name" class="small">
            <template v-if="f.kind === 'boolean'">
              <span class="check"><input v-model="answers[f.name]" type="checkbox" /> {{ f.label }}</span>
            </template>
            <template v-else>
              <span class="muted">{{ f.label }}{{ f.required ? " *" : "" }}</span>
              <select v-if="f.kind === 'select'" v-model="answers[f.name]" :required="f.required">
                <option v-for="o in f.options" :key="String(o.value)" :value="o.value">{{ o.label }}</option>
              </select>
              <input v-else v-model="answers[f.name]" :type="f.kind" :required="f.required" autocomplete="off" />
            </template>
          </label>
          <div class="actions">
            <button class="primary small">{{ state.flow.fields.length ? "Далее" : "Добавить" }}</button>
            <button type="button" class="small" @click="flowClose">Отмена</button>
          </div>
        </form>
        <div v-else-if="state.flow.type === 'menu'" class="actions">
          <button v-for="c in state.flow.choices" :key="c.value" class="small" @click="flowAnswer({ next_step_id: c.value })">
            {{ c.label }}
          </button>
          <button class="small" @click="flowClose">Отмена</button>
        </div>
        <div v-else class="actions">
          <button v-if="state.flow.url" class="small" @click="desktop.open(state.flow.url)">Открыть страницу</button>
          <button class="primary small" @click="flowClose">{{ state.flow.type === "create_entry" ? "Готово" : "Закрыть" }}</button>
        </div>
      </div>

      <div v-if="adding" class="card">
        <b>Новые устройства</b>
        <div v-if="!state.home.discovered.length" class="small muted">В сети ничего нового не найдено.</div>
        <div v-for="d in state.home.discovered" :key="d.flow_id" class="line">
          <div class="what">{{ d.title }} <span class="badge">{{ d.handler }}</span></div>
          <button class="small primary" :disabled="!!state.flow" @click="flowOpen(d.flow_id, d.title)">Добавить</button>
        </div>
        <div class="small muted">Устройство, добавленное в приложении производителя, появится после «Найти новые»:</div>
        <div v-for="s in state.home.integrations" :key="s.entry_id" class="line">
          <div class="what">{{ s.domain }} <span class="small muted">· {{ s.title }} · {{ s.devices }}</span></div>
          <button class="small" :disabled="state.homeBusy === s.entry_id" @click="homeReload(s.entry_id)">
            {{ state.homeBusy === s.entry_id ? "Ищу…" : "Найти новые" }}
          </button>
        </div>
        <div v-if="state.home.url" class="actions">
          <button class="small" @click="desktop.open(state.home.url + '/config/integrations/dashboard')">
            Другой производитель — в Home Assistant
          </button>
        </div>
        <label v-if="hidden" class="check small">
          <input v-model="showSecondary" type="checkbox" />
          <span>Показывать настройки устройств ({{ hidden }})</span>
        </label>
      </div>

      <NowView v-if="room === NOW && !query.trim()" />
      <template v-else>
        <div v-if="!visible.length" class="empty">
          {{ query.trim() ? `Ничего не найдено по запросу «${query.trim()}».` : "Устройств нет." }}
        </div>
        <div class="board">
          <section v-for="r in visible" :key="r.name" class="room">
            <header>
              <h4>{{ r.name || "Без комнаты" }}</h4>
              <div class="sensors">
                <span v-for="s in r.sensors" :key="s.entity_id" class="reading" :title="s.name">
                  {{ iconOf(s) }} {{ reading(s) }}
                </span>
              </div>
              <button v-if="r.lightsOn.length > 1" class="small quiet" @click="lightsOff(r.lightsOn)">Выключить свет</button>
              <button v-if="state.role === 'owner' && r.tiles.length" class="small quiet" title="Запомнить состояние комнаты как сцену" @click="startCapture(r.name)">
                📸 В сцену
              </button>
            </header>
            <div class="grid">
              <DeviceTile v-for="i in r.tiles" :key="i.entity_id" :item="i" />
            </div>
            <details v-for="g in r.folded" :key="g.device" class="fold">
              <summary>{{ g.device }} <span class="badge">{{ g.items.length }}</span></summary>
              <div class="grid">
                <DeviceTile v-for="i in g.items" :key="i.entity_id" :item="i" short />
              </div>
            </details>
          </section>
        </div>
      </template>
    </template>
  </div>
</template>

<style scoped>
.home { max-width: 1440px; width: 100%; margin: 0 auto; }
.head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
.head-left { display: flex; align-items: center; gap: 8px; }
h3, h4 { margin: 0; }
.card { display: flex; flex-direction: column; gap: 8px; }
.err { color: var(--danger); cursor: pointer; }
.ok-note { color: var(--ok); cursor: pointer; border-color: color-mix(in srgb, var(--ok) 35%, var(--line)); }
.quick-bar, .report-card { border-color: color-mix(in srgb, var(--accent) 40%, var(--line)); }
.quick-row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.quick-row input { flex: 1 1 180px; min-width: 140px; }
.pre { white-space: pre-wrap; }
.actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.actions button.on { border-color: var(--accent); color: var(--accent); }
.icon-btn { min-width: 38px; padding: 8px; }

.search-box {
  display: flex; align-items: center; gap: 6px;
  padding: 0 6px 0 11px; min-height: 38px;
  background: var(--surface); border: 1px solid var(--line); border-radius: 999px;
  color: var(--muted);
  transition: border-color var(--motion), box-shadow var(--motion);
}
.search-box:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 18%, transparent);
  color: var(--text);
}
/* .q — чтобы перебить общий стиль полей (у того такой же вес селектора, и рамка поля вылезала внутри поиска) */
.search-box input.q {
  border: 0 !important; background: transparent !important; padding: 6px 2px; width: 155px; font-size: 13.5px;
  box-shadow: none !important;
}
@media (max-width: 520px) {
  /* телефон: поиск — во всю строку, кнопки — под ним одной лентой */
  .actions .search-box { flex: 1 1 100%; }
  .actions .search-box input.q { width: auto; flex: 1; min-width: 0; }
}
.clear-btn { padding: 4px; min-width: 26px; min-height: 26px; border-radius: 50%; color: var(--muted); }

.check { display: flex; align-items: center; gap: 10px; min-height: 44px; cursor: pointer; }
.line { display: flex; align-items: center; gap: 8px; padding-top: 8px; border-top: 1px solid var(--line); }
.what { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.flow { border-color: var(--accent); }
.fields { display: flex; flex-direction: column; gap: 8px; }
.fields label { display: flex; flex-direction: column; gap: 4px; }

.strip { display: flex; gap: 8px; overflow-x: auto; scrollbar-width: none; padding-bottom: 2px; flex: none; }
.strip::-webkit-scrollbar { display: none; }
.pill { border-radius: 999px; padding: 0 15px; min-height: 38px; font-size: 13.5px; white-space: nowrap; flex: none; }
.pill.active {
  border-color: color-mix(in srgb, var(--accent) 55%, transparent);
  background: color-mix(in srgb, var(--accent) 14%, var(--surface-2));
  color: var(--accent);
  font-weight: 600;
}
.count {
  margin-left: 2px; padding: 0 6px; border-radius: 999px; font-size: 11.5px;
  background: color-mix(in srgb, var(--text) 10%, transparent); color: var(--text);
}

.board { display: grid; grid-template-columns: 1fr; gap: 18px; align-items: start; }
@media (min-width: 900px) { .board { grid-template-columns: repeat(auto-fill, minmax(380px, 1fr)); gap: 20px 24px; } }
.room {
  display: flex; flex-direction: column; gap: 10px; min-width: 0;
  padding: 14px; border-radius: calc(var(--radius) + 2px);
  background: color-mix(in srgb, var(--surface) 42%, transparent);
  border: 1px solid var(--line);
}
.room > header { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; }
.room h4 { font-size: 15.5px; font-weight: 650; margin-right: auto; }
.sensors { display: flex; flex-wrap: wrap; gap: 6px; }
.reading {
  font-size: 12.5px; color: var(--muted);
  padding: 2px 8px; border-radius: 999px;
  background: var(--surface); border: 1px solid var(--line);
}
.quiet { min-height: 32px; padding: 4px 10px; font-size: 12.5px; }

.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 10px; }
/* телефон: две плитки в ряд даже внутри карточки комнаты (там ~300 px) */
@media (max-width: 520px) { .grid { grid-template-columns: repeat(auto-fill, minmax(132px, 1fr)); } }
@media (max-width: 299px) { .grid { grid-template-columns: 1fr; } }
.fold {
  border-top: 1px solid var(--line);
  padding-top: 4px;
}
.fold > summary { cursor: pointer; min-height: 40px; display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: 13.5px; font-weight: 500; }
.fold[open] > summary { margin-bottom: 8px; color: var(--text); }
</style>
