<script setup lang="ts">
/**
 * Настройки ядра для владельца — вместо правки .env. Значения сохраняются в data/settings.json на машине ядра
 * и перекрывают .env; вступают в силу после перезапуска ядра (кнопка здесь же). Имя и слова активации — сразу.
 * Ключи и токены можно задать или заменить, но не увидеть: ядро отдаёт только «задан» или «не задан».
 */
import { computed, onMounted, reactive, ref } from "vue";
import type { SettingField, SettingsReport } from "../lib/api";
import { api, refreshStatus } from "../lib/state";

const report = ref<SettingsReport | null>(null);
const draft = reactive<Record<string, string | null>>({}); // изменённое, ещё не сохранённое; null — вернуть из .env
const note = ref("");
const busy = ref(false);
const restarting = ref(false);

const SOURCE: Record<string, string> = { app: "из приложения", env: "из .env", default: "по умолчанию" };
const LIVE = new Set([
  "JARVIS_WAKE_WORDS", "JARVIS_TTS_VOICE", "JARVIS_QUIET_HOURS",
  "JARVIS_CONFIRM_ENTITIES", "JARVIS_WEBHOOK_TOKEN",
  "JARVIS_MODE", "JARVIS_AGENT_SOFT_USD",
  "JARVIS_DOOR_ALERT_MIN", "JARVIS_EXTRA_MCP", "JARVIS_DAILY_DIGEST_AT",
]); // ядро применяет сразу, без перезапуска
const previewing = ref(false);
let previewAudio: HTMLAudioElement | null = null;
let previewUrl = "";

function stopPreview() {
  if (previewAudio) {
    previewAudio.pause();
    previewAudio = null;
  }
  if (previewUrl) {
    URL.revokeObjectURL(previewUrl);
    previewUrl = "";
  }
  previewing.value = false;
}

async function playVoicePreview(voice: string) {
  if (previewing.value) {
    stopPreview();
    return;
  }
  previewing.value = true;
  note.value = "";
  try {
    const blob = await api.speechPreview(voice);
    previewUrl = URL.createObjectURL(blob);
    const audio = new Audio(previewUrl);
    previewAudio = audio;
    audio.onended = stopPreview;
    audio.onerror = () => {
      stopPreview();
      note.value = "❌ Не удалось воспроизвести образец голоса";
    };
    await audio.play();
  } catch (e) {
    stopPreview();
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
  }
}
const groups = computed(() => {
  const out = new Map<string, SettingField[]>();
  for (const f of report.value?.fields ?? []) out.set(f.group, [...(out.get(f.group) ?? []), f]);
  return [...out.entries()];
});
const dirty = computed(() => Object.keys(draft).length);

const current = (f: SettingField) => (f.key in draft ? draft[f.key] ?? "" : f.value ?? "");
function edit(f: SettingField, value: string) {
  if (value === (f.value ?? "") && f.kind !== "secret") delete draft[f.key];
  else draft[f.key] = value;
}
const reset = (f: SettingField) => (draft[f.key] = null);
const undo = (f: SettingField) => delete draft[f.key];

async function load() {
  try {
    report.value = await api.settings();
  } catch (e) {
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
  }
}
async function save() {
  busy.value = true;
  note.value = "";
  try {
    const changes = Object.fromEntries(Object.entries(draft).filter(([, v]) => v !== undefined));
    report.value = await api.saveSettings(changes);
    for (const key of Object.keys(draft)) delete draft[key];
    const changed = report.value.changed ?? [];
    note.value = !changed.length ? "Ничего не изменилось"
      : changed.every((k) => LIVE.has(k)) ? "✅ Сохранено и уже действует"
      : `✅ Сохранено: ${changed.length}`;
    if (changed.includes("JARVIS_WAKE_WORDS")) void refreshStatus(); // новое имя — в подсказках на всех вкладках
  } catch (e) {
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
  } finally {
    busy.value = false;
  }
}
async function restart() {
  restarting.value = true;
  note.value = "Ядро перезапускается…";
  try {
    await api.restartCore();
  } catch (e) {
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
    restarting.value = false;
    return;
  }
  await new Promise((r) => setTimeout(r, 3000)); // ядро останавливается и поднимается заново
  for (let i = 0; i < 30; i++) {
    try {
      report.value = await api.settings();
      note.value = "✅ Ядро перезапущено, настройки применены.";
      break;
    } catch {
      await new Promise((r) => setTimeout(r, 1000));
    }
  }
  restarting.value = false;
}
onMounted(load);
</script>

<template>
  <div class="card core">
    <b>Настройки ядра</b>
    <p class="small muted">
      Вместо правки .env. Изменения хранятся на машине ядра и вступают в силу после перезапуска ядра;
      имя и слова активации — сразу.
      Ключи можно задать или заменить, но не посмотреть.
    </p>
    <div v-if="report?.restart" class="restart">
      <span>Сохранённое ещё не применено.</span>
      <button class="primary small" :disabled="restarting" @click="restart">{{ restarting ? "Перезапускаю…" : "Перезапустить ядро" }}</button>
    </div>

    <details v-for="[group, fields] in groups" :key="group" class="group">
      <summary>{{ group }}</summary>
      <div v-for="f in fields" :key="f.key" class="field" :class="{ changed: f.key in draft }">
        <div class="label">
          <span>{{ f.title }}</span>
          <span class="badge">{{ f.key in draft ? (draft[f.key] === null ? "вернётся из .env" : "изменено") : SOURCE[f.source] }}</span>
        </div>

        <label v-if="f.kind === 'bool'" class="check">
          <input type="checkbox" :checked="current(f) === '1'" @change="edit(f, ($event.target as HTMLInputElement).checked ? '1' : '')" />
          <span>{{ current(f) === "1" ? "включено" : "выключено" }}</span>
        </label>
        <select v-else-if="f.kind === 'select'" :value="current(f)" @change="edit(f, ($event.target as HTMLSelectElement).value)">
          <option v-for="o in f.options" :key="o" :value="o">{{ o || "— по умолчанию —" }}</option>
        </select>
        <textarea
          v-else-if="f.kind === 'list'" rows="3" :value="current(f)" spellcheck="false"
          @input="edit(f, ($event.target as HTMLTextAreaElement).value)"
        ></textarea>
        <template v-else-if="f.kind === 'secret'">
          <div class="small muted">{{ f.set ? "задан" : "не задан" }}</div>
          <input
            type="password" autocomplete="off" :placeholder="f.set ? 'Новое значение — заменит текущее' : 'Значение'"
            :value="f.key in draft ? draft[f.key] ?? '' : ''" @input="edit(f, ($event.target as HTMLInputElement).value)"
          />
          <button v-if="f.set && !(f.key in draft)" class="small" @click="edit(f, '')">Очистить</button>
        </template>
        <template v-else>
          <input
            :type="f.kind === 'number' ? 'number' : 'text'" :min="f.kind === 'number' ? f.low : undefined"
            :max="f.kind === 'number' ? f.high : undefined" step="any" :value="current(f)"
            :list="f.options.length ? `opt-${f.key}` : undefined" spellcheck="false"
            @input="edit(f, ($event.target as HTMLInputElement).value)"
          />
          <datalist v-if="f.options.length" :id="`opt-${f.key}`">
            <option v-for="o in f.options" :key="o" :value="o"></option>
          </datalist>
        </template>

        <div v-if="f.hint" class="small muted">{{ f.hint }}</div>
        <div class="row">
          <button
            v-if="f.key === 'JARVIS_TTS_VOICE'"
            type="button"
            class="small"
            @click="playVoicePreview(current(f))"
          >
            {{ previewing ? "⏹ Стоп" : "🔊 Прослушать" }}
          </button>
          <button v-if="f.key in draft" class="small" @click="undo(f)">Отменить</button>
          <button v-else-if="f.source === 'app'" class="small" @click="reset(f)">Вернуть из .env</button>
        </div>
      </div>
    </details>

    <div class="actions">
      <button class="primary" :disabled="busy || !dirty" @click="save">Сохранить{{ dirty ? ` (${dirty})` : "" }}</button>
      <span v-if="note" class="small" role="status">{{ note }}</span>
    </div>
  </div>
</template>

<style scoped>
.core { display: flex; flex-direction: column; gap: 10px; }
p { margin: 0; }
.restart { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 10px 12px; border-radius: 12px;
  background: color-mix(in srgb, var(--warn) 16%, transparent); }
.group { border-top: 1px solid var(--line); }
.group > summary { cursor: pointer; min-height: 44px; display: flex; align-items: center; font-weight: 600; }
.field { display: flex; flex-direction: column; gap: 6px; padding: 10px 0; border-top: 1px dashed var(--line); }
.field.changed .label span:first-child { color: var(--accent); }
.label { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.check { display: flex; align-items: center; gap: 8px; min-height: 40px; cursor: pointer; }
.check input { width: 20px; height: 20px; }
select, textarea { font: inherit; color: inherit; background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 8px 10px; }
textarea { resize: vertical; font-family: ui-monospace, monospace; font-size: 13px; }
.row { display: flex; gap: 8px; }
.row:empty { display: none; }
.actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; position: sticky; bottom: 0;
  background: var(--surface); padding: 8px 0 2px; }
@media (min-width: 1100px) { .actions { position: static; } } /* в колонках липкая кнопка наезжала на группы */
</style>
