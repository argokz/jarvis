<script setup lang="ts">
/**
 * Изменения запуска по файлам: diff файла грузится, только когда его раскрыли. Без списка файлов
 * (запуск упал раньше, чем ядро их посчитало) — весь diff одним блоком. Код показывается текстом, не HTML.
 */
import { computed, reactive } from "vue";
import type { RunFile } from "../lib/api";
import { diffLines, fileNums, needsDiff } from "../lib/code";
import { api } from "../lib/state";

const props = defineProps<{ runId: string; files: RunFile[] }>();

const ALL = ""; // ключ для diff целиком: у настоящего файла путь не пустой
const shown = computed<RunFile[]>(() => (props.files.length ? props.files : [{ path: ALL, added: 0, removed: 0, status: "", binary: false }]));
const loaded = reactive<Record<string, { text: string; error: string; busy: boolean }>>({});

// загруженное и идущее не перечитываем; неудачную попытку повторяем при следующем раскрытии
async function load(file: string) {
  if (!needsDiff(loaded[file])) return;
  loaded[file] = { text: "", error: "", busy: true };
  try {
    loaded[file].text = await api.runDiff(props.runId, file === ALL ? undefined : file);
  } catch (e) {
    loaded[file].error = e instanceof Error ? e.message : String(e);
  } finally {
    loaded[file].busy = false;
  }
}
const toggled = (file: string, e: Event) => {
  if ((e.target as HTMLDetailsElement).open) void load(file);
};
const short = (path: string) => (path.length > 60 ? "…" + path.slice(-59) : path);
</script>

<template>
  <div class="diff">
    <details v-for="f in shown" :key="f.path" @toggle="toggled(f.path, $event)">
      <summary>
        <span class="path" :title="f.path">{{ f.path === ALL ? "Все изменения" : short(f.path) }}</span>
        <span v-if="f.path !== ALL" class="nums">
          <span v-if="f.binary" class="muted">{{ fileNums(f) }}</span>
          <template v-else><span class="plus">+{{ f.added }}</span> <span class="minus">−{{ f.removed }}</span></template>
        </span>
      </summary>
      <div v-if="loaded[f.path]?.busy" class="small muted pad">Загружаю…</div>
      <div v-else-if="loaded[f.path]?.error" class="small err pad">
        {{ loaded[f.path].error }}
        <button class="small retry" @click="load(f.path)">Повторить</button>
      </div>
      <pre v-else-if="loaded[f.path]" class="code"><code><span v-for="(l, i) in diffLines(loaded[f.path].text)" :key="i" :class="l.kind">{{ l.text }}</span></code></pre>
    </details>
  </div>
</template>

<style scoped>
.diff { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
details { border: 1px solid var(--line); border-radius: 10px; background: var(--surface); min-width: 0; }
summary {
  cursor: pointer; min-height: 44px; display: flex; align-items: center; gap: 8px; padding: 0 12px;
  font-family: ui-monospace, monospace; font-size: 13px;
}
summary { list-style: none; }
summary::-webkit-details-marker { display: none; }
summary::before { content: "▸"; color: var(--muted); }
details[open] > summary::before { content: "▾"; }
.path { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.nums { flex: none; }
.plus { color: var(--ok); }
.minus { color: var(--danger); }
.pad { padding: 8px 12px; }
.err { color: var(--danger); display: flex; flex-wrap: wrap; align-items: center; gap: 8px; overflow-wrap: anywhere; }
.retry { min-height: 44px; }
/* длинные строки кода прокручиваются только внутри блока, страница не уезжает вбок */
.code {
  margin: 0; padding: 8px 0; overflow-x: auto; max-height: 60dvh; overflow-y: auto;
  font: 12px/1.5 ui-monospace, monospace; border-top: 1px solid var(--line);
}
/* подсветка строки тянется на ширину самой длинной строки, а не только видимой части */
.code code { display: inline-block; min-width: 100%; font: inherit; }
.code span { display: block; padding: 0 12px; white-space: pre; min-height: 1.5em; }
.code .add { background: color-mix(in srgb, var(--ok) 16%, transparent); }
.code .del { background: color-mix(in srgb, var(--danger) 16%, transparent); }
.code .hunk { color: var(--ai); }
.code .meta { color: var(--muted); }
</style>
