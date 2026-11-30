<script setup lang="ts">
/**
 * Встроенный просмотрщик и редактор заметок Obsidian-vault с BM25-поиском.
 */
import { computed, onMounted, ref } from "vue";
import type { VaultHit, VaultNoteItem } from "../lib/api";
import { api } from "../lib/state";
import Icon from "./Icon.vue";
import RichText from "./RichText.vue";

const FOLDERS: [string, string][] = [
  ["", "Все"],
  ["10_Projects", "Проекты"],
  ["40_Journal", "Журнал"],
  ["20_Areas", "Области"],
  ["30_Resources", "Ресурсы"],
];

const folder = ref("");
const query = ref("");
const notes = ref<VaultNoteItem[]>([]);
const hits = ref<VaultHit[]>([]);
const searching = ref(false);
const loading = ref(false);

const activePath = ref("");
const activeContent = ref("");
const originalContent = ref("");
const editing = ref(false);
const saving = ref(false);
const creating = ref(false);
const newPath = ref("");
const msg = ref("");
const err = ref("");

const dirty = computed(() => activeContent.value !== originalContent.value);

async function loadList() {
  loading.value = true;
  err.value = "";
  try {
    notes.value = await api.vaultNotes(folder.value, 100);
    if (!activePath.value && notes.value.length) {
      const profile = notes.value.find((n) => n.path === "00_Profile.md");
      await openNote((profile ?? notes.value[0]).path);
    }
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  } finally {
    loading.value = false;
  }
}

async function runSearch() {
  const q = query.value.trim();
  if (!q) {
    hits.value = [];
    return;
  }
  searching.value = true;
  err.value = "";
  try {
    hits.value = await api.vaultSearch(q, 20);
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  } finally {
    searching.value = false;
  }
}

async function openNote(path: string) {
  err.value = "";
  msg.value = "";
  try {
    const n = await api.vaultNote(path);
    activePath.value = n.path;
    activeContent.value = n.content;
    originalContent.value = n.content;
    editing.value = false;
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

async function saveNote() {
  if (!activePath.value) return;
  saving.value = true;
  err.value = "";
  msg.value = "";
  try {
    await api.vaultSaveNote(activePath.value, activeContent.value);
    originalContent.value = activeContent.value;
    msg.value = `✅ Сохранено: ${activePath.value}`;
    void loadList();
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  } finally {
    saving.value = false;
  }
}

async function createNote() {
  let p = newPath.value.trim().replace(/^\/+/, "");
  if (!p) return;
  if (!p.toLowerCase().endsWith(".md")) p += ".md";
  err.value = "";
  msg.value = "";
  try {
    const title = p.split("/").pop()?.replace(/\.md$/i, "") || "Заметка";
    const initial = `# ${title}\n\n`;
    await api.vaultSaveNote(p, initial);
    creating.value = false;
    newPath.value = "";
    await loadList();
    await openNote(p);
    editing.value = true;
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

function onEditorKey(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
    e.preventDefault();
    if (dirty.value) void saveNote();
  }
}

onMounted(() => {
  void loadList();
});
</script>

<template>
  <div class="vault">
    <div class="bar">
      <input
        v-model="query"
        class="grow"
        placeholder="BM25-поиск по базе знаний (vault)…"
        @keyup.enter="runSearch"
      />
      <button type="button" class="small primary" :disabled="searching" @click="runSearch">Найти</button>
      <button v-if="query" type="button" class="small" @click="query = ''; hits = []">Сброс</button>
      <button type="button" class="small" @click="creating = !creating">
        <Icon name="plus" :size="14" />
        <span>Новая</span>
      </button>
    </div>

    <form v-if="creating" class="card bar" @submit.prevent="createNote">
      <input v-model="newPath" class="grow" placeholder="Путь заметки, например: 30_Resources/Идеи.md" />
      <button class="small primary" :disabled="!newPath.trim()">Создать</button>
      <button type="button" class="small" @click="creating = false">Отмена</button>
    </form>

    <div class="pills">
      <button
        v-for="[id, label] in FOLDERS"
        :key="id"
        type="button"
        class="small pill"
        :class="{ active: folder === id }"
        @click="folder = id; hits = []; void loadList()"
      >
        {{ label }}
      </button>
    </div>

    <div v-if="err" class="small err" @click="err = ''">{{ err }}</div>
    <div v-if="msg" class="small ok" @click="msg = ''">{{ msg }}</div>

    <div class="split">
      <aside class="list card">
        <div v-if="hits.length" class="small muted list-cap">Найдено по запросу ({{ hits.length }})</div>
        <button
          v-for="h in hits"
          :key="`hit:${h.path}`"
          type="button"
          class="note-row"
          :class="{ on: activePath === h.path }"
          @click="openNote(h.path)"
        >
          <b>{{ h.title }}</b>
          <span class="small muted truncate">{{ h.path }}</span>
          <span class="small muted snippet">{{ h.snippet }}</span>
        </button>

        <template v-if="!hits.length">
          <div v-if="loading" class="small muted list-cap">Загружаю заметки…</div>
          <div v-else-if="!notes.length" class="small muted list-cap">Заметок в этой папке нет.</div>
          <button
            v-for="n in notes"
            :key="n.path"
            type="button"
            class="note-row"
            :class="{ on: activePath === n.path }"
            @click="openNote(n.path)"
          >
            <b>{{ n.title }}</b>
            <span class="small muted truncate">{{ n.path }}</span>
          </button>
        </template>
      </aside>

      <section class="viewer card">
        <div v-if="!activePath" class="small muted empty-v">Выберите заметку слева или создайте новую.</div>
        <template v-else>
          <div class="v-head">
            <code class="truncate">{{ activePath }}</code>
            <div class="v-btns">
              <button type="button" class="small" @click="editing = !editing">
                {{ editing ? "Просмотр" : "Редактировать" }}
              </button>
              <button
                v-if="editing"
                type="button"
                class="small primary"
                :disabled="!dirty || saving"
                @click="saveNote"
              >
                {{ saving ? "Сохраняю…" : "Сохранить" }}
              </button>
            </div>
          </div>
          <textarea
            v-if="editing"
            v-model="activeContent"
            class="editor"
            spellcheck="false"
            @keydown="onEditorKey"
          />
          <div v-else class="preview scroll">
            <RichText :text="activeContent || '(пустая заметка)'" />
          </div>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.vault { display: flex; flex-direction: column; gap: 10px; }
.bar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.grow { flex: 1 1 200px; min-width: 150px; }
.pills { display: flex; gap: 6px; flex-wrap: wrap; }
.pill { border-radius: 999px; }
.pill.active {
  border-color: color-mix(in srgb, var(--accent) 55%, transparent);
  background: color-mix(in srgb, var(--accent) 14%, var(--surface-2));
  color: var(--accent);
  font-weight: 600;
}
.err { color: var(--danger); cursor: pointer; }
.ok { color: var(--ok); cursor: pointer; }
.split { display: grid; grid-template-columns: minmax(200px, 260px) minmax(0, 1fr); gap: 10px; align-items: start; }
@media (max-width: 720px) { .split { grid-template-columns: 1fr; } }
.list { display: flex; flex-direction: column; gap: 4px; max-height: 520px; overflow-y: auto; padding: 8px; }
.list-cap { padding: 4px 6px; }
.note-row {
  display: flex; flex-direction: column; align-items: flex-start; gap: 2px;
  text-align: left; border: 1px solid transparent; background: transparent;
  border-radius: 9px; padding: 7px 9px; width: 100%;
}
.note-row:hover { background: var(--surface-2); }
.note-row.on { background: color-mix(in srgb, var(--accent) 12%, var(--surface-2)); border-color: color-mix(in srgb, var(--accent) 45%, transparent); }
.truncate { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.snippet { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.viewer { display: flex; flex-direction: column; gap: 10px; min-height: 360px; max-height: 560px; }
.v-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; border-bottom: 1px solid var(--line); padding-bottom: 8px; }
.v-btns { display: flex; gap: 6px; }
.editor {
  flex: 1; min-height: 320px; width: 100%; resize: vertical; padding: 10px;
  border-radius: 10px; border: 1px solid var(--line); background: var(--surface-2); color: var(--text);
  font: 13px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.preview { flex: 1; overflow-y: auto; padding-right: 4px; }
.empty-v { padding: 32px 12px; text-align: center; }
</style>
