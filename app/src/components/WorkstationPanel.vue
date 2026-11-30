<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import type { BrowserTab, InstalledApp, RunningApp, SystemdUnit, TabSession } from "../lib/api";
import { api, sendText, state } from "../lib/state";
import Icon from "./Icon.vue";

type Section = "tabs" | "apps" | "services" | "terminal";
const section = ref<Section>("apps");
const note = ref("");
const err = ref("");
const busy = ref(false);

function clearMsg() {
  note.value = "";
  err.value = "";
}

// ── 1. Вкладки браузера ──────────────────────────────────────────────────────
const tabMode = ref<"extension" | "cdp" | "basic">("basic");
const tabs = ref<BrowserTab[]>([]);
const tabSessions = ref<TabSession[]>([]);
const tabFilter = ref("");
const newTabUrl = ref("");
const sessionName = ref("");
const closeOnSave = ref(false);
const readPreview = ref<{ title: string; url: string; text: string } | null>(null);

const filteredTabs = computed(() => {
  const q = tabFilter.value.trim().toLowerCase();
  if (!q) return tabs.value;
  return tabs.value.filter((t) => t.title.toLowerCase().includes(q) || t.url.toLowerCase().includes(q));
});

async function loadTabs() {
  clearMsg();
  try {
    const [r, sess] = await Promise.all([api.pcTabs(), api.pcTabSessions()]);
    tabMode.value = r.mode;
    tabs.value = r.tabs;
    tabSessions.value = sess;
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

async function openTab() {
  if (!newTabUrl.value.trim()) return;
  clearMsg();
  try {
    await api.pcTabAct({ action: "open", url: newTabUrl.value.trim() });
    note.value = `Открыта вкладка: ${newTabUrl.value.trim()}`;
    newTabUrl.value = "";
    await loadTabs();
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

async function tabCommand(action: "close" | "activate" | "reload", tabId?: string, query?: string) {
  clearMsg();
  try {
    await api.pcTabAct({ action, tab_id: tabId, query });
    await loadTabs();
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

async function inspectTab(tabId?: string, url?: string) {
  clearMsg();
  busy.value = true;
  try {
    const r = await api.pcTabAct({ action: "read", tab_id: tabId, url });
    readPreview.value = {
      title: String(r.title || "(без заголовка)"),
      url: String(r.url || url || ""),
      text: String(r.selection || r.text || ""),
    };
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}

function sendTabToAgent() {
  if (!readPreview.value) return;
  const p = readPreview.value;
  state.tab = "chat";
  void sendText(
    `Сделай структурированную выжимку страницы «${p.title}» (${p.url}):\n\n${p.text.slice(0, 8000)}`,
  );
}

async function saveSession() {
  if (!sessionName.value.trim()) return;
  clearMsg();
  try {
    const r = await api.pcTabAct({
      action: "save_session",
      session: sessionName.value.trim(),
      query: tabFilter.value.trim(),
      close_saved: closeOnSave.value,
    });
    note.value = `💾 Сессия «${r.name}» сохранена (${r.count} вкл.)`;
    sessionName.value = "";
    await loadTabs();
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

async function restoreSession(name: string) {
  clearMsg();
  try {
    const r = await api.pcTabAct({ action: "restore_session", session: name });
    note.value = `▶ Восстановлена сессия «${name}» (${r.opened} вкл.)`;
    await loadTabs();
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

async function removeSession(name: string) {
  clearMsg();
  try {
    await api.pcTabAct({ action: "delete_session", session: name });
    await loadTabs();
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

async function copyExtConfig() {
  const payload = JSON.stringify({ server: state.conn.server, token: state.conn.token });
  try {
    await navigator.clipboard.writeText(payload);
    note.value = "✅ Строка подключения скопирована: вставьте её во всплывающее окно расширения Jarvis Tabs.";
  } catch {
    err.value = "Не удалось скопировать в буфер обмена.";
  }
}

// ── 2. Приложения ПК ─────────────────────────────────────────────────────────
const appView = ref<"running" | "installed">("running");
const appQuery = ref("");
const runningApps = ref<RunningApp[]>([]);
const installedApps = ref<InstalledApp[]>([]);

async function loadApps() {
  clearMsg();
  busy.value = true;
  try {
    if (appView.value === "running") {
      runningApps.value = await api.pcRunningApps(appQuery.value.trim());
    } else {
      installedApps.value = await api.pcInstalledApps(appQuery.value.trim());
    }
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}

async function actApp(action: "launch" | "close", query: string) {
  clearMsg();
  try {
    const r = await api.pcAppAct(action, query);
    note.value = action === "launch" ? `▶ Запущено: ${r.name}` : `⏹ Закрыто: ${r.name}`;
    setTimeout(() => void loadApps(), 600);
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

// ── 3. Службы systemd ────────────────────────────────────────────────────────
const svcScope = ref<"user" | "system">("user");
const svcQuery = ref("");
const units = ref<SystemdUnit[]>([]);
const openedLogsUnit = ref("");
const unitLogs = ref("");
const deletingUnit = ref("");
const creatingSvc = ref(false);
const newSvc = reactive({
  unit: "",
  exec_start: "",
  workdir: "",
  description: "",
  autostart: true,
});

async function loadServices() {
  clearMsg();
  busy.value = true;
  try {
    units.value = await api.pcServices(svcScope.value, svcQuery.value.trim());
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}

async function toggleLogs(unit: string) {
  if (openedLogsUnit.value === unit) {
    openedLogsUnit.value = "";
    return;
  }
  openedLogsUnit.value = unit;
  unitLogs.value = "Загружаю журнал…";
  try {
    const r = await api.pcServiceLogs(unit, svcScope.value, 45);
    unitLogs.value = r.logs;
  } catch (e) {
    unitLogs.value = `Ошибка: ${e instanceof Error ? e.message : e}`;
  }
}

async function actService(action: "start" | "stop" | "restart" | "enable" | "disable" | "remove", unit: string) {
  clearMsg();
  deletingUnit.value = "";
  try {
    await api.pcServiceAct({ action, unit });
    note.value = `✅ Служба ${unit}: ${action}`;
    setTimeout(() => void loadServices(), 700);
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

async function submitNewService() {
  clearMsg();
  try {
    await api.pcServiceAct({
      action: "create",
      unit: newSvc.unit.trim(),
      exec_start: newSvc.exec_start.trim(),
      workdir: newSvc.workdir.trim(),
      description: newSvc.description.trim(),
      autostart: newSvc.autostart,
    });
    note.value = `✅ Служба ${newSvc.unit.trim()} создана и добавлена в systemd`;
    creatingSvc.value = false;
    newSvc.unit = "";
    newSvc.exec_start = "";
    newSvc.workdir = "";
    newSvc.description = "";
    await loadServices();
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  }
}

// ── 4. Поиск в терминале ─────────────────────────────────────────────────────
type TermKind = "processes" | "ports" | "text" | "files" | "logs";
const TERM_MODES: [TermKind, string, string][] = [
  ["processes", "Процессы (ps)", "chrome, python, code…"],
  ["ports", "Порты (ss)", "8000, 8123, 5173…"],
  ["text", "Текст в коде (rg)", "Строка или функция для поиска"],
  ["files", "Файлы", "Часть имени файла (.md, config…)"],
  ["logs", "Логи (journalctl)", "error, warning, jarvis…"],
];
const termKind = ref<TermKind>("processes");
const termQuery = ref("");
const termOutput = ref("");
const termCount = ref<number | null>(null);

async function runTerminalSearch() {
  clearMsg();
  busy.value = true;
  try {
    const r = await api.pcTerminalSearch(termKind.value, termQuery.value.trim());
    termOutput.value = r.output;
    termCount.value = r.count;
  } catch (e) {
    err.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}

watch([section, appView, svcScope], () => {
  if (section.value === "tabs") void loadTabs();
  else if (section.value === "apps") void loadApps();
  else if (section.value === "services") void loadServices();
  else if (section.value === "terminal" && termOutput.value === "") void runTerminalSearch();
});

onMounted(() => {
  void loadApps();
});
</script>

<template>
  <div class="card ws-card full-span">
    <div class="ws-head">
      <div>
        <b>Управление рабочей станцией</b>
        <div class="small muted">Вкладки браузера, приложения, службы systemd и поиск в терминале</div>
      </div>
      <div class="seg" role="tablist">
        <button type="button" :class="{ on: section === 'apps' }" @click="section = 'apps'">🖥️ Приложения</button>
        <button type="button" :class="{ on: section === 'tabs' }" @click="section = 'tabs'">🌐 Вкладки</button>
        <button type="button" :class="{ on: section === 'services' }" @click="section = 'services'">⚙️ Службы</button>
        <button type="button" :class="{ on: section === 'terminal' }" @click="section = 'terminal'">⌨️ Терминал</button>
      </div>
    </div>

    <div v-if="err" class="msg err small" @click="err = ''">{{ err }}</div>
    <div v-if="note" class="msg ok small" @click="note = ''">{{ note }}</div>

    <!-- 1. ПРИЛОЖЕНИЯ ПК -->
    <div v-if="section === 'apps'" class="pane">
      <div class="bar">
        <div class="pills">
          <button type="button" class="pill small" :class="{ active: appView === 'running' }" @click="appView = 'running'">
            Запущенные ({{ runningApps.length }})
          </button>
          <button type="button" class="pill small" :class="{ active: appView === 'installed' }" @click="appView = 'installed'">
            Установленные
          </button>
        </div>
        <input
          v-model="appQuery"
          class="grow"
          :placeholder="appView === 'running' ? 'Фильтр запущенных…' : 'Найти программу (телеграм, хром, код)…'"
          @keyup.enter="loadApps"
        />
        <button type="button" class="small" :disabled="busy" @click="loadApps">
          <Icon name="refresh" :size="14" />
          <span>Обновить</span>
        </button>
      </div>

      <div v-if="appView === 'running'" class="list">
        <div v-if="!runningApps.length" class="small muted empty-row">Нет подходящих запущенных программ.</div>
        <div v-for="a in runningApps" :key="a.key" class="item-row">
          <div class="info">
            <b>{{ a.name }}</b>
            <span class="small muted">{{ a.key }} · {{ a.mem_mb }} МБ · проц. {{ a.procs }}</span>
          </div>
          <span v-if="a.protected" class="badge">системное</span>
          <button v-else type="button" class="small danger" @click="actApp('close', a.key)">Закрыть</button>
        </div>
      </div>

      <div v-else class="list">
        <div v-if="!installedApps.length" class="small muted empty-row">Ничего не найдено.</div>
        <div v-for="a in installedApps" :key="a.id" class="item-row">
          <div class="info">
            <b>{{ a.name }}</b>
            <span class="small muted">{{ a.comment || a.id }}</span>
          </div>
          <button type="button" class="small primary" @click="actApp('launch', a.name)">
            <Icon name="play" :size="13" />
            <span>Запустить</span>
          </button>
        </div>
      </div>
    </div>

    <!-- 2. ВКЛАДКИ БРАУЗЕРА -->
    <div v-else-if="section === 'tabs'" class="pane">
      <form class="bar" @submit.prevent="openTab">
        <input v-model="newTabUrl" class="grow" placeholder="Открыть сайт в новой вкладке (habr.com, https://…)" />
        <button class="small primary" :disabled="!newTabUrl.trim()">Открыть вкладку</button>
        <button type="button" class="small" @click="loadTabs">
          <Icon name="refresh" :size="14" />
        </button>
      </form>

      <div v-if="tabMode === 'basic'" class="ext-hint small">
        <div>
          <b>Подключите живой мост вкладок Chrome / Brave / Яндекс:</b>
          откройте <code>chrome://extensions</code> → включите «Режим разработчика» → «Загрузить распакованное» →
          выберите папку <code>extensions/jarvis-tabs</code> в проекте Jarvis и вставьте строку подключения:
        </div>
        <button type="button" class="small" @click="copyExtConfig">📋 Скопировать строку подключения</button>
      </div>

      <div v-if="tabs.length" class="bar">
        <input v-model="tabFilter" class="grow" placeholder="Фильтр открытых вкладок по названию или сайту…" />
        <button type="button" class="small" :disabled="busy" @click="inspectTab()">📖 Прочитать активную</button>
        <button
          v-if="tabFilter.trim() && tabMode !== 'basic'"
          type="button"
          class="small danger"
          @click="tabCommand('close', '', tabFilter.trim())"
        >
          Закрыть совпавшие ({{ filteredTabs.length }})
        </button>
      </div>

      <form v-if="tabs.length || tabSessions.length" class="bar small" @submit.prevent="saveSession">
        <input v-model="sessionName" class="grow" placeholder="Сохранить открытые вкладки как сессию («работа», «статьи»)…" />
        <label v-if="tabMode !== 'basic'" class="check-inline">
          <input v-model="closeOnSave" type="checkbox" />
          <span>и закрыть</span>
        </label>
        <button class="small" :disabled="!sessionName.trim() || !tabs.length">💾 Сохранить сессию</button>
      </form>

      <div v-if="tabSessions.length" class="sessions-bar small">
        <span class="muted">Сессии:</span>
        <div v-for="s in tabSessions" :key="s.name" class="sess-chip">
          <button type="button" class="small ghost" :title="`Открыть ${s.tabs.length} вкладок`" @click="restoreSession(s.name)">
            📂 {{ s.name }} ({{ s.tabs.length }})
          </button>
          <button type="button" class="small danger-icon" title="Удалить сессию" @click="removeSession(s.name)">✕</button>
        </div>
      </div>

      <div v-if="readPreview" class="sub-box small">
        <div class="bar">
          <b class="grow truncate">📖 {{ readPreview.title }}</b>
          <button type="button" class="small primary" @click="sendTabToAgent">В чат для выжимки</button>
          <button type="button" class="small" @click="readPreview = null">Скрыть</button>
        </div>
        <pre class="log-view">{{ readPreview.text.slice(0, 1500) || "(текст страницы пуст)" }}</pre>
      </div>

      <div class="list">
        <div v-if="!filteredTabs.length" class="small muted empty-row">
          {{ tabMode === "basic" ? "Сейчас нет играющих медиа-вкладок (подключите расширение выше для всех вкладок)." : "Открытых вкладок нет." }}
        </div>
        <div v-for="t in filteredTabs" :key="t.id" class="item-row">
          <div class="info">
            <div>
              <span v-if="t.audible" title="Звучит">🔊 </span>
              <span v-if="t.active" class="badge ok-b">активна</span>
              <b>{{ t.title || "(без названия)" }}</b>
            </div>
            <span v-if="t.url" class="small muted truncate">{{ t.url }}</span>
          </div>
          <template v-if="tabMode !== 'basic'">
            <button type="button" class="small" title="Прочитать текст страницы" @click="inspectTab(t.id, t.url)">📖</button>
            <button v-if="!t.active" type="button" class="small" @click="tabCommand('activate', t.id)">Перейти</button>
            <button v-if="tabMode === 'extension'" type="button" class="small" title="Обновить" @click="tabCommand('reload', t.id)">↻</button>
            <button type="button" class="small danger" title="Закрыть вкладку" @click="tabCommand('close', t.id)">✕</button>
          </template>
        </div>
      </div>
    </div>

    <!-- 3. СЛУЖБЫ SYSTEMD -->
    <div v-else-if="section === 'services'" class="pane">
      <div class="bar">
        <div class="pills">
          <button type="button" class="pill small" :class="{ active: svcScope === 'user' }" @click="svcScope = 'user'">
            Пользовательские (--user)
          </button>
          <button type="button" class="pill small" :class="{ active: svcScope === 'system' }" @click="svcScope = 'system'">
            Системные (просмотр)
          </button>
        </div>
        <input v-model="svcQuery" class="grow" placeholder="Поиск службы (jarvis, docker, pipewire…)" @keyup.enter="loadServices" />
        <button v-if="svcScope === 'user'" type="button" class="small primary" @click="creatingSvc = !creatingSvc">
          <Icon name="plus" :size="14" />
          <span>Добавить</span>
        </button>
        <button type="button" class="small" @click="loadServices">
          <Icon name="refresh" :size="14" />
        </button>
      </div>

      <form v-if="creatingSvc && svcScope === 'user'" class="svc-create" @submit.prevent="submitNewService">
        <b>Новая пользовательская служба (~/.config/systemd/user/)</b>
        <div class="grid2">
          <input v-model="newSvc.unit" placeholder="Имя службы (например, my-bot)" required />
          <input v-model="newSvc.description" placeholder="Описание (необязательно)" />
        </div>
        <input v-model="newSvc.exec_start" placeholder="Команда запуска (например, /usr/bin/python3 main.py)" required />
        <input v-model="newSvc.workdir" placeholder="Рабочая папка (например, ~/projects/my-bot)" />
        <label class="chk small">
          <input v-model="newSvc.autostart" type="checkbox" />
          <span>Включить автозапуск и запустить сразу</span>
        </label>
        <div class="bar">
          <button class="small primary">Создать службу</button>
          <button type="button" class="small" @click="creatingSvc = false">Отмена</button>
        </div>
      </form>

      <div class="list">
        <div v-if="!units.length" class="small muted empty-row">Службы не найдены.</div>
        <div v-for="u in units" :key="`${u.scope}:${u.unit}`" class="svc-block">
          <div class="item-row">
            <div class="info">
              <div class="svc-title">
                <i class="dot" :class="u.active === 'active' ? 'on' : u.active === 'failed' ? 'bad' : ''"></i>
                <b>{{ u.unit }}</b>
                <span class="badge" :class="{ 'ok-b': u.active === 'active', 'err-b': u.active === 'failed' }">
                  {{ u.active }} ({{ u.sub }})
                </span>
                <span v-if="u.enabled" class="badge">автозапуск</span>
              </div>
              <span class="small muted">{{ u.description }}</span>
            </div>
            <div class="svc-btns">
              <button type="button" class="small" @click="toggleLogs(u.unit)">
                {{ openedLogsUnit === u.unit ? "Скрыть логи" : "Логи" }}
              </button>
              <template v-if="u.scope === 'user'">
                <button v-if="u.active !== 'active'" type="button" class="small primary" @click="actService('start', u.unit)">Старт</button>
                <button v-else type="button" class="small" @click="actService('restart', u.unit)">Рестарт</button>
                <button v-if="u.active === 'active' && !u.protected" type="button" class="small danger" @click="actService('stop', u.unit)">Стоп</button>
                <template v-if="u.custom">
                  <button v-if="deletingUnit === u.unit" type="button" class="small danger" @click="actService('remove', u.unit)">Удалить?</button>
                  <button v-else type="button" class="small muted" title="Удалить unit-файл" @click="deletingUnit = u.unit">
                    <Icon name="trash" :size="14" />
                  </button>
                </template>
              </template>
            </div>
          </div>
          <pre v-if="openedLogsUnit === u.unit" class="term-out">{{ unitLogs }}</pre>
        </div>
      </div>
    </div>

    <!-- 4. ПОИСК В ТЕРМИНАЛЕ -->
    <div v-else class="pane">
      <div class="pills">
        <button
          v-for="[id, label] in TERM_MODES" :key="id" type="button" class="pill small"
          :class="{ active: termKind === id }" @click="termKind = id; runTerminalSearch()"
        >
          {{ label }}
        </button>
      </div>
      <form class="bar" @submit.prevent="runTerminalSearch">
        <input
          v-model="termQuery"
          class="grow"
          :placeholder="TERM_MODES.find((m) => m[0] === termKind)?.[2] || 'Запрос…'"
        />
        <button class="small primary" :disabled="busy">{{ busy ? "Ищу…" : "Найти" }}</button>
      </form>
      <div v-if="termCount !== null" class="small muted">Найдено строк: {{ termCount }}</div>
      <pre class="term-out">{{ termOutput || "Введите запрос и нажмите «Найти»." }}</pre>
    </div>
  </div>
</template>

<style scoped>
.ws-card { display: flex; flex-direction: column; gap: 12px; }
.full-span { grid-column: 1 / -1; }
.ws-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; flex-wrap: wrap; }
.seg {
  display: flex; flex-wrap: wrap; gap: 4px; padding: 4px;
  background: var(--surface-2); border: 1px solid var(--line); border-radius: 11px;
}
.seg button {
  border: 0; background: transparent; box-shadow: none; border-radius: 8px;
  padding: 6px 11px; min-height: 34px; font-size: 13px; color: var(--muted);
}
.seg button.on { background: var(--surface); color: var(--text); font-weight: 600; box-shadow: var(--shadow-sm); }

.pane { display: flex; flex-direction: column; gap: 10px; }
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

.msg { padding: 8px 11px; border-radius: 10px; cursor: pointer; }
.msg.err { background: color-mix(in srgb, var(--danger) 14%, var(--surface-2)); color: var(--danger); }
.msg.ok { background: color-mix(in srgb, var(--ok) 14%, var(--surface-2)); color: var(--ok); }

.ext-hint {
  display: flex; flex-direction: column; gap: 8px; align-items: flex-start;
  padding: 10px 12px; border-radius: 11px;
  background: color-mix(in srgb, var(--accent) 10%, var(--surface-2));
  border: 1px solid color-mix(in srgb, var(--accent) 32%, transparent);
}
.ext-hint code { padding: 1px 5px; border-radius: 5px; background: var(--surface); font-size: 12px; }

.list {
  display: flex; flex-direction: column; max-height: 360px; overflow-y: auto;
  border: 1px solid var(--line); border-radius: 11px; padding: 2px 10px;
  background: color-mix(in srgb, var(--surface-2) 40%, transparent);
}
.empty-row { padding: 14px 4px; text-align: center; }
.item-row {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 8px 0; border-bottom: 1px solid var(--line); flex-wrap: wrap;
}
.item-row:last-child, .svc-block:last-child .item-row { border-bottom: 0; }
.svc-block { border-bottom: 1px solid var(--line); }
.svc-block:last-child { border-bottom: 0; }
.info { display: flex; flex-direction: column; gap: 2px; min-width: 0; flex: 1; }
.truncate { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 480px; }
.svc-title { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.svc-btns { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }

.dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); display: inline-block; }
.dot.on { background: var(--ok); box-shadow: 0 0 7px color-mix(in srgb, var(--ok) 60%, transparent); }
.dot.bad { background: var(--danger); }
.ok-b { color: var(--ok); background: color-mix(in srgb, var(--ok) 13%, var(--surface-2)); }
.err-b { color: var(--danger); background: color-mix(in srgb, var(--danger) 13%, var(--surface-2)); }

.svc-create {
  display: flex; flex-direction: column; gap: 8px; padding: 12px; border-radius: 11px;
  background: var(--surface-2); border: 1px solid color-mix(in srgb, var(--accent) 40%, var(--line));
}
.grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 8px; }
.chk, .check-inline { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
.sessions-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.sess-chip {
  display: inline-flex; align-items: center; gap: 2px; padding: 2px 4px;
  border-radius: 999px; background: var(--surface-2); border: 1px solid var(--line);
}
.danger-icon { padding: 2px 6px; min-height: 24px; color: var(--danger); border: 0; background: transparent; }
.sub-box {
  display: flex; flex-direction: column; gap: 6px; padding: 10px;
  border-radius: 10px; background: var(--surface-2); border: 1px solid var(--line);
}
.log-view {
  margin: 0; padding: 8px 10px; border-radius: 8px; background: #0b0d11; color: #dfe6f2;
  font: 12px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  max-height: 180px; overflow: auto; white-space: pre-wrap; word-break: break-word;
}

.term-out {
  margin: 4px 0 8px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #0b0d11;
  color: #dfe6f2;
  border: 1px solid var(--line);
  font: 12px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  max-height: 290px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
