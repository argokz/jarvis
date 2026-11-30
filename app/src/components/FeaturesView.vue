<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import type { Feature } from "../lib/api";
import type { Service } from "../lib/desktop";
import { seconds, STATE_NAMES, usd } from "../lib/format";
import {
  api, checkSpeech, refreshDesktop, refreshPcTelemetry, refreshSpending, refreshStatus, refreshTimings, serviceAction, setAutostart, state, tryPhrase,
} from "../lib/state";
import Icon from "./Icon.vue";
import WorkstationPanel from "./WorkstationPanel.vue";

const confirmSleep = ref(false);
const pcNote = ref("");
const digestNote = ref("");
const savingDigest = ref(false);

async function saveDailyDigest() {
  savingDigest.value = true;
  digestNote.value = "";
  try {
    const r = await api.memoryDigest();
    digestNote.value = `📝 Сохранено в ${r.file} (${r.turns} обращ.)`;
  } catch (e) {
    digestNote.value = `❌ ${e instanceof Error ? e.message : e}`;
  } finally {
    savingDigest.value = false;
  }
}

function refresh() {
  void refreshStatus();
  void refreshTimings();
  void refreshSpending(14);
  void refreshPcTelemetry();
  void refreshDesktop();
}

async function switchSink(sinkId: string) {
  pcNote.value = "";
  try {
    await api.pcSetSink(sinkId);
    await refreshPcTelemetry();
    pcNote.value = "✅ Аудиовыход переключён";
  } catch (e) {
    pcNote.value = `❌ ${e instanceof Error ? e.message : e}`;
  }
}

async function runPcPower(action: "lock" | "suspend") {
  confirmSleep.value = false;
  pcNote.value = "";
  try {
    const r = await api.pcPower(action);
    pcNote.value = `✅ ${r.text}`;
  } catch (e) {
    pcNote.value = `❌ ${e instanceof Error ? e.message : e}`;
  }
}
onMounted(refresh);

const maxDaySpend = computed(() => Math.max(0.001, ...(state.spending?.days.map((d) => d.usd) ?? [0])));

const busy = computed(() => state.sending || state.voice.phase !== "idle");
const counts = computed(() => {
  const list = state.report?.features ?? [];
  return { ready: list.filter((f) => f.state === "ready").length, all: list.length };
});
const spendPct = computed(() => {
  const sp = state.report?.spent_today;
  if (!sp?.cap || sp.cap <= 0) return null;
  return Math.min(100, Math.round((sp.usd / sp.cap) * 100));
});
const check = computed(() => {
  const c = state.speechCheck;
  if (!c) return "";
  if (c.error) return `❌ ${c.error}`;
  const took = `синтез ${seconds(c.tts_s)}, распознавание ${seconds(c.stt_s)}`;
  return c.ok ? `✅ Речь в порядке: ${took}` : `⚠️ Сказано «${c.said}», услышано «${c.heard}» (${took})`;
});
const order = (f: Feature) => ({ ready: 0, down: 1, setup: 2, off: 3 })[f.state];
const features = computed(() => [...(state.report?.features ?? [])].sort((a, b) => order(a) - order(b)));

function toggle(s: Service) {
  void serviceAction(s.unit, s.enabled || s.active ? "disable" : "enable");
}
</script>

<template>
  <div class="page scroll cols">
    <div class="head">
      <h3>Функции и состояние</h3>
      <button class="small" @click="refresh">
        <Icon name="refresh" :size="15" />
        <span>Обновить</span>
      </button>
    </div>

    <div v-if="!state.report" class="empty">Нет сводки от ядра: проверьте подключение на вкладке «Настройки».</div>
    <template v-else>
      <div class="card hero-card">
        <div class="title">
          <b>{{ state.report.name }}</b>
          <span class="badge ready">работает {{ counts.ready }} из {{ counts.all }}</span>
        </div>

        <div class="metrics">
          <div class="metric">
            <span class="small muted">Расход сегодня</span>
            <strong>{{ usd(state.report.spent_today.usd) }}</strong>
            <span v-if="state.report.spent_today.cap" class="small muted">лимит {{ usd(state.report.spent_today.cap) }}</span>
          </div>
          <div class="metric">
            <span class="small muted">Ходов за день</span>
            <strong>{{ state.report.spent_today.turns }}</strong>
          </div>
          <div class="metric">
            <span class="small muted">Микрофонов</span>
            <strong>{{ state.report.mics }}</strong>
          </div>
        </div>

        <div v-if="spendPct !== null" class="progress" :title="`Использовано ${spendPct}% дневного потолка`">
          <i :style="{ width: `${spendPct}%` }" :class="{ warn: spendPct >= 75, danger: spendPct >= 95 }"></i>
        </div>

        <div class="small muted legend">
          <span>⚡ быстрая модель (вслух, доли цента)</span>
          <span>🧠 агент (заметки, файлы, интернет)</span>
        </div>
        <div class="actions">
          <button class="small" :disabled="state.checkingSpeech" @click="checkSpeech">
            {{ state.checkingSpeech ? "Проверяю…" : "Проверить синтез и распознавание" }}
          </button>
          <button class="small" :disabled="savingDigest" @click="saveDailyDigest">
            {{ savingDigest ? "Записываю…" : "📝 Итоги дня в журнал" }}
          </button>
        </div>
        <div v-if="check" class="small check-res" role="status">{{ check }}</div>
        <div v-if="digestNote" class="small check-res" role="status">{{ digestNote }}</div>
      </div>

      <div v-if="state.timings && state.timings.count > 0" class="card">
        <div class="title">
          <b>Скорость голосового ответа</b>
          <span v-if="state.timings.warm_share !== null" class="badge ready">
            кэш {{ Math.round(state.timings.warm_share * 100) }}%
          </span>
        </div>
        <div class="small muted">Медиана по последним {{ state.timings.count }} ответам:</div>
        <div class="timings-grid">
          <div class="t-box">
            <span class="small muted">STT</span>
            <b>{{ state.timings.median_ms.stt_ms ?? "—" }} мс</b>
          </div>
          <div class="t-box">
            <span class="small muted">Модель</span>
            <b>{{ state.timings.median_ms.model_ms ?? "—" }} мс</b>
          </div>
          <div class="t-box">
            <span class="small muted">TTS</span>
            <b>{{ state.timings.median_ms.tts_ms ?? "—" }} мс</b>
          </div>
          <div class="t-box accent">
            <span class="small muted">Первый звук</span>
            <b>{{ state.timings.median_ms.total_ms ?? "—" }} мс</b>
          </div>
        </div>
      </div>

      <div v-if="state.spending" class="card">
        <div class="title">
          <b>Расходы за 14 дней</b>
          <span class="badge">{{ usd(state.spending.total_usd) }} · {{ state.spending.total_turns }} ход.</span>
        </div>
        <div class="bars" role="img" aria-label="Расходы по дням за последние две недели">
          <div
            v-for="d in state.spending.days" :key="d.date" class="bar-col"
            :title="`${d.date.slice(5)}: ${usd(d.usd)} (${d.turns} ход.)`"
          >
            <div class="bar-track">
              <i :style="{ height: `${d.usd > 0 ? Math.max(8, Math.round((d.usd / maxDaySpend) * 100)) : 0}%` }"></i>
            </div>
            <span class="bar-lbl">{{ d.date.slice(8) }}</span>
          </div>
        </div>
        <div class="src-grid small">
          <span>⚡ Быстрая: <b>{{ usd(state.spending.by_source.fast) }}</b></span>
          <span>🧠 Агент: <b>{{ usd(state.spending.by_source.agent) }}</b></span>
          <span v-if="state.spending.by_source.code > 0">🧑‍💻 Код: <b>{{ usd(state.spending.by_source.code) }}</b></span>
          <span v-if="state.spending.cache.hit_share !== null">
            📦 Из кэша: <b>{{ Math.round(state.spending.cache.hit_share * 100) }}%</b>
          </span>
        </div>
      </div>

      <div v-if="state.services.length || state.autostart !== null || state.pcTelemetry?.enabled" class="card">
        <div class="title">
          <b>Этот компьютер</b>
          <div class="pc-badges">
            <span v-if="state.pcTelemetry?.mic_busy" class="badge setup" :title="state.pcTelemetry.mic_apps?.join(', ')">🎙 микрофон занят</span>
            <span v-if="state.pcTelemetry?.camera_busy" class="badge setup">📷 камера занята</span>
            <span v-if="state.pcTelemetry?.call?.in_call" class="badge setup" :title="`Источник: ${state.pcTelemetry.call.reason}`">
              📞 звонок{{ state.pcTelemetry.call.paused.length ? " · медиа на паузе" : "" }}
            </span>
          </div>
        </div>

        <div v-if="state.pcTelemetry?.enabled" class="timings-grid">
          <div class="t-box">
            <span class="small muted">CPU</span>
            <b>{{ state.pcTelemetry.cpu_pct ?? 0 }}%</b>
          </div>
          <div class="t-box">
            <span class="small muted">ОЗУ</span>
            <b>{{ state.pcTelemetry.ram_used_gb }}/{{ state.pcTelemetry.ram_total_gb }} ГБ</b>
          </div>
          <div class="t-box">
            <span class="small muted">Диск (своб.)</span>
            <b>{{ state.pcTelemetry.disk_free_gb }} ГБ</b>
          </div>
          <div class="t-box">
            <span class="small muted">Температура</span>
            <b>{{ state.pcTelemetry.temp_c != null ? `${state.pcTelemetry.temp_c}°C` : "—" }}</b>
          </div>
        </div>

        <div v-if="state.pcTelemetry?.sinks?.length" class="sink-row">
          <span class="small muted">Аудиовыход:</span>
          <select
            class="sink-select"
            :value="state.pcTelemetry.sinks.find((s) => s.default)?.id ?? state.pcTelemetry.sinks[0]?.id"
            @change="switchSink(($event.target as HTMLSelectElement).value)"
          >
            <option v-for="sk in state.pcTelemetry.sinks" :key="sk.id" :value="sk.id">
              {{ sk.name }}{{ sk.default ? " (по умолчанию)" : "" }}
            </option>
          </select>
        </div>

        <div v-if="state.pcTelemetry?.enabled" class="actions">
          <button class="small" @click="runPcPower('lock')">🔒 Заблокировать экран</button>
          <template v-if="confirmSleep">
            <button class="small danger" @click="runPcPower('suspend')">Усыпить ПК?</button>
            <button class="small" @click="confirmSleep = false">Отмена</button>
          </template>
          <button v-else class="small" @click="confirmSleep = true">🌙 Режим сна</button>
        </div>
        <div v-if="pcNote" class="small check-res" role="status">{{ pcNote }}</div>

        <label v-if="state.autostart !== null" class="row">
          <input type="checkbox" :checked="state.autostart" @change="setAutostart(!state.autostart)" />
          <span class="small">Запускать окно при входе в систему (в трее)</span>
        </label>
        <div v-for="s in state.services" :key="s.unit" class="svc">
          <i class="lamp" :class="{ on: s.active }"></i>
          <div class="what">
            <div>{{ s.title }} <span class="badge" :class="{ ready: s.active }">{{ s.active ? "работает" : "остановлена" }}</span></div>
            <div class="small muted">{{ s.note }}</div>
          </div>
          <button v-if="s.optional" class="small" :disabled="state.serviceBusy === s.unit" @click="toggle(s)">
            {{ s.enabled || s.active ? "Выключить" : "Включить" }}
          </button>
          <button
            v-else class="small" :disabled="state.serviceBusy === s.unit"
            @click="serviceAction(s.unit, s.active ? 'restart' : 'start')"
          >
            {{ s.active ? "Перезапустить" : "Запустить" }}
          </button>
        </div>
      </div>

      <WorkstationPanel v-if="state.pcTelemetry?.enabled" />

      <div v-for="f in features" :key="f.id" class="card feat" :class="f.state">
        <div class="title">
          <b>{{ f.title }}</b>
          <span class="badge" :class="f.state">{{ STATE_NAMES[f.state] }}</span>
        </div>
        <div v-if="f.note" class="small muted">{{ f.note }}</div>
        <div v-if="f.hint" class="small hint">Чтобы включить: {{ f.hint }}</div>
        <div v-if="f.tries.length" class="tries">
          <div v-for="t in f.tries" :key="t.text" class="try">
            <button class="small try-btn" :disabled="busy" :title="t.via === 'fast' ? 'Быстрая модель' : 'Агент'" @click="tryPhrase(t)">
              <span>{{ t.via === "fast" ? "⚡" : "🧠" }} {{ t.text }}</span>
            </button>
            <span v-if="t.effect" class="small muted">{{ t.effect }}</span>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.head { display: flex; justify-content: space-between; align-items: center; }
h3 { margin: 0; }
.card { display: flex; flex-direction: column; gap: 8px; }
.feat.off, .feat.setup { opacity: 0.82; }
.feat.down { border-color: color-mix(in srgb, var(--danger) 42%, var(--line)); }
.title { display: flex; justify-content: space-between; align-items: center; gap: 8px; }

.badge.ready {
  color: var(--ok);
  background: color-mix(in srgb, var(--ok) 13%, var(--surface-2));
  border-color: color-mix(in srgb, var(--ok) 30%, transparent);
}
.badge.down {
  color: var(--danger);
  background: color-mix(in srgb, var(--danger) 13%, var(--surface-2));
  border-color: color-mix(in srgb, var(--danger) 32%, transparent);
}
.badge.setup {
  color: var(--warn);
  background: color-mix(in srgb, var(--warn) 13%, var(--surface-2));
  border-color: color-mix(in srgb, var(--warn) 30%, transparent);
}

.metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-top: 2px; }
.metric {
  display: flex; flex-direction: column; gap: 2px;
  padding: 8px 10px; border-radius: 10px;
  background: color-mix(in srgb, var(--surface-2) 60%, transparent);
  border: 1px solid var(--line);
}
.metric strong { font-size: 16px; }

.progress { height: 6px; border-radius: 999px; background: var(--surface-2); overflow: hidden; }
.progress i { display: block; height: 100%; background: var(--ok); border-radius: 999px; transition: width var(--motion); }
.progress i.warn { background: var(--warn); }
.progress i.danger { background: var(--danger); }

.timings-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 6px; }
.t-box {
  display: flex; flex-direction: column; gap: 2px;
  padding: 7px 8px; border-radius: 10px;
  background: color-mix(in srgb, var(--surface-2) 60%, transparent);
  border: 1px solid var(--line);
}
.t-box.accent {
  border-color: color-mix(in srgb, var(--accent) 42%, transparent);
  background: color-mix(in srgb, var(--accent) 12%, var(--surface));
}
.t-box b { font-size: 13.5px; }

.bars { display: grid; grid-template-columns: repeat(14, minmax(0, 1fr)); gap: 4px; align-items: end; padding-top: 4px; }
.bar-col { display: flex; flex-direction: column; align-items: center; gap: 4px; }
.bar-track {
  width: 100%; height: 54px; border-radius: 5px;
  background: color-mix(in srgb, var(--surface-2) 65%, transparent);
  display: flex; align-items: flex-end; overflow: hidden;
}
.bar-track i { width: 100%; background: var(--accent); border-radius: 5px 5px 0 0; transition: height var(--motion); }
.bar-lbl { font-size: 10px; color: var(--muted); }
.src-grid { display: flex; flex-wrap: wrap; gap: 6px 14px; color: var(--muted); padding-top: 2px; }
.src-grid b { color: var(--text); }

.legend { display: flex; flex-wrap: wrap; gap: 4px 14px; }
.actions { display: flex; gap: 8px; }
.check-res { padding: 8px 10px; border-radius: 10px; background: var(--surface-2); }
.hint { color: var(--warn); }
.tries { display: flex; flex-direction: column; gap: 6px; margin-top: 2px; }
.try { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.try-btn { text-align: left; justify-content: flex-start; border-radius: 999px; padding: 6px 12px; }
.row { display: flex; align-items: center; gap: 10px; cursor: pointer; min-height: 38px; }
.pc-badges { display: flex; gap: 6px; flex-wrap: wrap; }
.sink-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sink-select {
  flex: 1 1 180px; font: inherit; font-size: 13px; color: inherit;
  background: var(--surface-2); border: 1px solid var(--line); border-radius: 10px; padding: 6px 10px; min-height: 34px;
}
.svc { display: flex; align-items: center; gap: 10px; padding-top: 8px; border-top: 1px solid var(--line); }
.svc .what { flex: 1; min-width: 0; }
.lamp { width: 9px; height: 9px; border-radius: 50%; background: var(--muted); flex: none; }
.lamp.on { background: var(--ok); box-shadow: 0 0 8px color-mix(in srgb, var(--ok) 55%, transparent); }
</style>
