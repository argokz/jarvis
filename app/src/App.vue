<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import Character from "./components/Character.vue";
import Logo from "./components/Logo.vue";
import ChatView from "./components/ChatView.vue";
import HomeView from "./components/HomeView.vue";
import Icon, { type IconName } from "./components/Icon.vue";
import SignInView from "./components/SignInView.vue";
import { settle } from "./lib/avatar";
import { desktop } from "./lib/desktop";
import { usd } from "./lib/format";
import { splitTabs } from "./lib/nav";
import type { AssistantMode } from "./lib/api";
import {
  adoptLocal, callTalk, connect, hangUp, scheduleAction, setCallVolume, setCameraAllow, setTheme, state, stopCameraWatchers, switchMode,
  type Tab,
} from "./lib/state";
import type { ThemeMode } from "./lib/tokens";

// Экраны, кроме чата, дома и входа, — отдельными частями: первый экран рисуется быстрее (на ТВ заметно),
// а остальные подгружаются в простое, чтобы переход на вкладку был мгновенным.
const LOADERS = {
  AvatarView: () => import("./components/AvatarView.vue"),
  DeviceSheet: () => import("./components/DeviceSheet.vue"),
  FeaturesView: () => import("./components/FeaturesView.vue"),
  ProjectSheet: () => import("./components/ProjectSheet.vue"),
  ProjectsView: () => import("./components/ProjectsView.vue"),
  CamerasView: () => import("./components/CamerasView.vue"),
  MusicView: () => import("./components/MusicView.vue"),
  CinemaView: () => import("./components/CinemaView.vue"),
  QuickView: () => import("./components/QuickView.vue"),
  RunSheet: () => import("./components/RunSheet.vue"),
  ScenariosView: () => import("./components/ScenariosView.vue"),
  SettingsView: () => import("./components/SettingsView.vue"),
  SimpleView: () => import("./components/SimpleView.vue"),
  TasksView: () => import("./components/TasksView.vue"),
};
const AvatarView = defineAsyncComponent(LOADERS.AvatarView);
const DeviceSheet = defineAsyncComponent(LOADERS.DeviceSheet);
const FeaturesView = defineAsyncComponent(LOADERS.FeaturesView);
const ProjectSheet = defineAsyncComponent(LOADERS.ProjectSheet);
const ProjectsView = defineAsyncComponent(LOADERS.ProjectsView);
const CamerasView = defineAsyncComponent(LOADERS.CamerasView);
const MusicView = defineAsyncComponent(LOADERS.MusicView);
const CinemaView = defineAsyncComponent(LOADERS.CinemaView);
const QuickView = defineAsyncComponent(LOADERS.QuickView);
const RunSheet = defineAsyncComponent(LOADERS.RunSheet);
const ScenariosView = defineAsyncComponent(LOADERS.ScenariosView);
const SettingsView = defineAsyncComponent(LOADERS.SettingsView);
const SimpleView = defineAsyncComponent(LOADERS.SimpleView);
const TasksView = defineAsyncComponent(LOADERS.TasksView);
const preload = () => Object.values(LOADERS).forEach((load) => void load().catch(() => undefined));

const ALL_TABS: { id: Tab; label: string; icon: IconName }[] = [
  { id: "chat", label: "Чат", icon: "chat" },
  { id: "home", label: "Дом", icon: "home" },
  { id: "features", label: "Функции", icon: "features" },
  { id: "tasks", label: "Задачи", icon: "tasks" },
  { id: "scenarios", label: "Сценарии", icon: "scenarios" },
  { id: "music", label: "Музыка", icon: "music" },
  { id: "cinema", label: "Кино", icon: "film" },
  { id: "cameras", label: "Камеры", icon: "camera" },
  { id: "projects", label: "Проекты", icon: "projects" },
  { id: "settings", label: "Настройки", icon: "settings" },
];
// жильцу — дом, сценарии и подключение; остальное ядро ему всё равно не отдаст
const RESIDENT: Tab[] = ["home", "scenarios", "settings"];
const tabs = computed(() => (state.role === "resident" ? ALL_TABS.filter((t) => RESIDENT.includes(t.id)) : ALL_TABS));
const wide = typeof matchMedia === "undefined" ? null : matchMedia("(min-width: 900px)");
const narrow = ref(wide ? !wide.matches : false);
const onWideChange = (e: MediaQueryListEvent) => (narrow.value = !e.matches);
wide?.addEventListener("change", onWideChange);

const nav = computed(() => splitTabs(tabs.value, narrow.value));
const moreOpen = ref(false);
const moreTab = computed(() => nav.value.more.find((t) => t.id === state.tab));
const moreMenu = ref<HTMLElement>();

async function toggleMore() {
  moreOpen.value = !moreOpen.value;
  if (moreOpen.value) {
    await nextTick();
    moreMenu.value?.querySelector("button")?.focus();
  }
}
function pick(id: Tab) {
  state.tab = id;
  moreOpen.value = false;
}

const THEME_ORDER: ThemeMode[] = ["dark", "light", "auto"];
const THEME_LABEL: Record<ThemeMode, string> = { dark: "Тёмная тема", light: "Светлая тема", auto: "Тема как в системе" };
const THEME_ICON: Record<ThemeMode, IconName> = { dark: "moon", light: "sun", auto: "auto" };
function cycleTheme() {
  const next = THEME_ORDER[(THEME_ORDER.indexOf(state.theme) + 1) % THEME_ORDER.length];
  setTheme(next);
}

const MODE_ORDER: AssistantMode[] = ["normal", "focus", "guests", "night"];
const MODE_META: Record<AssistantMode, { icon: string; short: string; hint: string }> = {
  normal: { icon: "🟢", short: "Обычный", hint: "Режим: Обычный (нажмите, чтобы сменить)" },
  focus: { icon: "🎯", short: "Работаю", hint: "Режим: Работаю — тихо и без push (кроме тревог)" },
  guests: { icon: "👥", short: "Гости", hint: "Режим: Гости — без чтения личных дел вслух" },
  night: { icon: "🌙", short: "Ночь", hint: "Режим: Ночь — голос молчит, будильники звенят" },
};
function cycleMode() {
  const next = MODE_ORDER[(MODE_ORDER.indexOf(state.mode) + 1) % MODE_ORDER.length];
  void switchMode(next);
}

const assistantName = computed(() => state.report?.name || state.assistant || "Jarvis");
const headMood = computed(() => {
  if (state.voice.phase === "recording") return "listening" as const;
  if (state.voice.phase === "thinking" || state.sending) return "thinking" as const;
  if (state.voice.phase === "speaking") return "speaking" as const;
  return settle(state.avatar, Date.now()).mood;
});
const statusText = computed(
  () => ({ online: "на связи", connecting: "подключаюсь…", offline: "нет связи" })[state.status],
);
const quick = desktop.windowLabel === "quick" || (typeof location !== "undefined" && location.hash === "#quick");
const avatar = desktop.windowLabel === "avatar" || (typeof location !== "undefined" && location.hash === "#avatar");
const sheet = computed(() => state.home?.items.find((i) => i.entity_id === state.sheet) ?? null);
const ringing = computed(() => state.schedule.filter((s) => s.state === "ringing"));
const codeSheet = computed(() => state.role === "owner" && !!(state.projectSheet || state.runSheet));

function onKey(e: KeyboardEvent) {
  if (!e.altKey || e.ctrlKey || e.metaKey || codeSheet.value || state.sheet) return;
  const idx = Number(e.key) - 1;
  if (idx >= 0 && idx < tabs.value.length) {
    e.preventDefault();
    pick(tabs.value[idx].id);
  }
}

onMounted(async () => {
  window.addEventListener("keydown", onKey);
  await adoptLocal();
  if (!state.conn.token) state.tab = "settings";
  connect();
  const idle = (globalThis as { requestIdleCallback?: (cb: () => void) => void }).requestIdleCallback;
  if (idle) idle(preload);
  else setTimeout(preload, 1500);
});
onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKey);
  wide?.removeEventListener("change", onWideChange);
});
</script>

<template>
  <QuickView v-if="quick" />
  <AvatarView v-else-if="avatar && state.role === 'owner'" />
  <SignInView v-else-if="state.role === 'guest'" />
  <SimpleView v-else-if="state.role === 'simple'" />
  <div v-else class="shell" :inert="codeSheet">
    <nav class="tabs" aria-label="Разделы">
      <div class="brand">
        <button
          v-if="state.role === 'owner'" class="face" :title="`Окно персонажа: ${assistantName}`"
          :aria-label="`Открыть окно персонажа ${assistantName}`" @click="desktop.openAvatar()"
        >
          <Character :mood="headMood" :blink="false" />
        </button>
        <div class="brand-meta">
          <strong>{{ state.role === "owner" ? assistantName : "Jarvis" }}</strong>
          <span class="status small" :class="state.status" :title="state.conn.server">
            <i></i>{{ statusText }}
          </span>
        </div>
      </div>

      <button
        v-for="(t, i) in nav.shown" :key="t.id" class="nav-btn" :class="{ active: state.tab === t.id }"
        :aria-current="state.tab === t.id ? 'page' : undefined"
        :title="narrow ? t.label : `${t.label} (Alt+${i + 1})`"
        @click="pick(t.id)"
      >
        <span class="icon"><Icon :name="t.icon" :size="20" /></span>
        <span class="lbl">{{ t.label }}</span>
        <b v-if="t.id === 'tasks' && state.confirmations.length" class="dot">{{ state.confirmations.length }}</b>
      </button>

      <button
        v-if="nav.more.length" class="nav-btn" :class="{ active: !!moreTab }" aria-haspopup="menu" :aria-expanded="moreOpen"
        :title="moreTab ? moreTab.label : 'Ещё разделы'" @click="toggleMore"
      >
        <span class="icon"><Icon :name="moreTab ? moreTab.icon : 'more'" :size="20" /></span>
        <span class="lbl">{{ moreTab ? moreTab.label : "Ещё" }}</span>
      </button>

      <div v-if="moreOpen" ref="moreMenu" class="more" role="menu" aria-label="Ещё разделы" @keydown.esc="moreOpen = false">
        <button v-for="t in nav.more" :key="t.id" role="menuitem" :class="{ active: state.tab === t.id }" @click="pick(t.id)">
          <Icon :name="t.icon" :size="18" />
          <span>{{ t.label }}</span>
        </button>
      </div>

      <div class="side-foot">
        <Logo :size="20" class="side-logo" />
        <button
          v-if="state.role === 'owner'" type="button" class="ghost mode-btn" :title="MODE_META[state.mode].hint"
          @click="cycleMode"
        >
          <span>{{ MODE_META[state.mode].icon }}</span>
          <span class="small">{{ MODE_META[state.mode].short }}</span>
        </button>
        <div class="side-sub">
          <div v-if="state.role === 'owner' && state.report" class="spend small muted" title="Расход моделей за сегодня">
            <b>{{ usd(state.report.spent_today.usd) }}</b>
          </div>
          <button type="button" class="ghost theme-btn" :title="THEME_LABEL[state.theme]" :aria-label="THEME_LABEL[state.theme]" @click="cycleTheme">
            <Icon :name="THEME_ICON[state.theme]" :size="16" />
            <span class="small">{{ { dark: "Тёмная", light: "Светлая", auto: "Авто" }[state.theme] }}</span>
          </button>
        </div>
      </div>
    </nav>

    <div class="body">
      <header class="top">
        <button
          v-if="state.role === 'owner'" class="face mobile-only" :title="`Окно персонажа: ${assistantName}`"
          :aria-label="`Открыть окно персонажа ${assistantName}`" @click="desktop.openAvatar()"
        >
          <Character :mood="headMood" :blink="false" />
        </button>
        <strong class="top-title">
          <span class="mobile-only">{{ state.role === "owner" ? assistantName : "Jarvis" }}</span>
          <span class="desktop-only">{{ ALL_TABS.find((t) => t.id === state.tab)?.label }}</span>
          <span v-if="state.role === 'resident' && state.user" class="who"> · {{ state.user }}</span>
        </strong>
        <button
          v-if="state.role === 'owner'" type="button" class="ghost mobile-only mode-chip"
          :title="MODE_META[state.mode].hint" :aria-label="MODE_META[state.mode].hint" @click="cycleMode"
        >
          {{ MODE_META[state.mode].icon }} <span>{{ MODE_META[state.mode].short }}</span>
        </button>
        <button
          type="button" class="ghost icon-only mobile-only" :title="THEME_LABEL[state.theme]"
          :aria-label="THEME_LABEL[state.theme]" @click="cycleTheme"
        >
          <Icon :name="THEME_ICON[state.theme]" :size="18" />
        </button>
        <!-- на связи — только точка: текст нужен, когда что-то не так -->
        <span
          class="status pill-status mobile-only" :class="[state.status, { quiet: state.status === 'online' }]"
          :title="`${statusText}: ${state.conn.server}`" :aria-label="statusText" role="status"
        >
          <i></i><span v-if="state.status !== 'online'">{{ statusText }}</span>
        </span>
      </header>

      <!-- разговор с другим своим устройством: говорить — удерживая кнопку; завершить — всегда видно -->
      <div v-if="state.call" class="banner call-banner" role="status">
        <span class="rec" aria-hidden="true"></span>
        <span v-if="state.call.role === 'caller'">Разговор с «{{ state.call.name }}»: удерживайте кнопку и говорите, отпустите — слушайте</span>
        <span v-else>Разговор: «{{ state.call.name }}» слышит этот микрофон и говорит с вами</span>
        <button
          v-if="state.call.role === 'caller'" type="button" class="talk" :class="{ on: state.callTalking }"
          @pointerdown.prevent="callTalk(true)" @pointerup="callTalk(false)" @pointercancel="callTalk(false)"
          @pointerleave="state.callTalking && callTalk(false)" @contextmenu.prevent
        >{{ state.callTalking ? "🎙 Говорите…" : "🎙 Удерживайте" }}</button>
        <span class="vol" role="group" aria-label="Громкость собеседника">
          <button type="button" class="small" aria-label="Тише" :disabled="state.callVolume <= 1" @click="setCallVolume(state.callVolume - 1)">🔉</button>
          <span class="small">{{ state.callVolume }}</span>
          <button type="button" class="small" aria-label="Громче" :disabled="state.callVolume >= 5" @click="setCallVolume(state.callVolume + 1)">🔊</button>
        </span>
        <button type="button" class="small danger" @click="hangUp()">Завершить</button>
      </div>
      <div v-else-if="state.callNote" class="banner err-banner" @click="state.callNote = ''">{{ state.callNote }}</div>
      <!-- камеру этого устройства смотрят: видно всегда, остановить — в одно касание -->
      <div v-if="state.cameraWatchers.length" class="banner cam-banner" role="status">
        <span class="rec" aria-hidden="true"></span>
        <span>Камеру этого устройства смотрят: {{ state.cameraWatchers.join(", ") }}</span>
        <button type="button" class="small danger" @click="stopCameraWatchers()">Остановить</button>
        <button type="button" class="small ghost" title="Запретить смотреть камеру этого устройства" @click="setCameraAllow(false)">Запретить</button>
      </div>
      <div v-if="state.confirmations.length && state.tab !== 'tasks'" class="banner warn-banner" @click="state.tab = 'tasks'">
        <Icon name="alert" :size="18" />
        <span>Нужно подтверждение ({{ state.confirmations.length }}) — открыть</span>
      </div>
      <div v-for="r in ringing" :key="r.id" class="ring" role="alert">
        <Icon name="bell" :size="18" />
        <span>{{ r.title }}</span>
        <button class="primary small" @click="scheduleAction(r.id, 'stop')">Стоп</button>
        <button class="small" @click="scheduleAction(r.id, 'snooze')">Через 10 мин</button>
      </div>
      <div v-if="state.error" class="banner err-banner" role="alert" @click="state.error = ''">
        <span>{{ state.error }}</span>
        <Icon name="close" :size="15" />
      </div>
      <div v-if="state.health" class="banner err-banner" role="alert" @click="state.health = ''">
        <span>{{ state.health }}</span>
        <Icon name="close" :size="15" />
      </div>

      <main>
        <ChatView v-if="state.tab === 'chat'" />
        <HomeView v-else-if="state.tab === 'home'" />
        <FeaturesView v-else-if="state.tab === 'features'" />
        <TasksView v-else-if="state.tab === 'tasks'" />
        <ScenariosView v-else-if="state.tab === 'scenarios'" />
        <ProjectsView v-else-if="state.tab === 'projects'" />
        <CamerasView v-else-if="state.tab === 'cameras'" />
        <MusicView v-else-if="state.tab === 'music'" />
        <CinemaView v-else-if="state.tab === 'cinema'" />
        <SettingsView v-else @saved="state.tab = 'chat'" />
      </main>
    </div>
  </div>
  <DeviceSheet v-if="sheet" :item="sheet" @close="state.sheet = ''" />
  <ProjectSheet v-if="state.role === 'owner' && state.projectSheet" />
  <RunSheet v-if="state.role === 'owner' && state.runSheet" />
</template>

<style scoped>
.shell {
  height: 100%;
  display: flex;
  flex-direction: column;
  padding-top: var(--safe-top);
}
.body { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; order: -1; }
.desktop-only, .brand, .side-foot { display: none; }

.top {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--line);
  background: var(--bg);
  z-index: 4;
}
.top-title { margin-right: auto; font-size: 16px; font-weight: 650; }
.who { font-weight: 400; color: var(--muted); }
.icon-only { padding: 6px; min-width: 36px; min-height: 36px; border-radius: 999px; color: var(--muted); }

.face {
  width: 40px; height: 40px; padding: 0; border: 1px solid var(--line); overflow: hidden;
  background: var(--surface); border-radius: 50%; flex: none; box-shadow: none;
}
@media (hover: hover) { .face:hover { background: var(--surface-2); border-color: var(--line-strong); } }
.face :deep(svg) { width: 44px; height: 44px; margin: -2px; } /* у робота в рисунке поля под волны — в кнопке они не нужны */

.status { font-size: 12.5px; color: var(--muted); display: inline-flex; align-items: center; gap: 6px; }
.pill-status { padding: 4px 10px; border-radius: 999px; background: var(--surface); border: 1px solid var(--line); }
.pill-status.quiet { padding: 6px; background: transparent; border-color: transparent; }
.mode-chip { min-height: 34px; padding: 0 10px; border-radius: 999px; font-size: 13px; gap: 4px; color: var(--muted); }
.status i { width: 8px; height: 8px; border-radius: 50%; background: var(--danger); flex: none; }
.status.online i { background: var(--ok); box-shadow: 0 0 8px color-mix(in srgb, var(--ok) 60%, transparent); }
.status.connecting i { background: var(--warn); }

.banner, .ring {
  margin: 10px 16px 0;
  padding: 10px 14px;
  border-radius: 12px;
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 14px;
  border: 1px solid var(--line);
}
.banner { cursor: pointer; }
.banner span { flex: 1; min-width: 0; }
.warn-banner {
  background: color-mix(in srgb, var(--warn) 14%, var(--surface));
  border-color: color-mix(in srgb, var(--warn) 38%, transparent);
  color: var(--text);
}
.cam-banner {
  flex-wrap: wrap; cursor: default;
  background: color-mix(in srgb, var(--danger) 12%, var(--surface));
  border-color: color-mix(in srgb, var(--danger) 40%, var(--surface));
}
.call-banner { flex-wrap: wrap; cursor: default; background: color-mix(in srgb, var(--ok) 12%, var(--surface)); border-color: color-mix(in srgb, var(--ok) 40%, var(--surface)); }
.call-banner .rec { width: 10px; height: 10px; border-radius: 50%; background: var(--ok); flex: none; animation: rec 1.4s ease-in-out infinite; }
.vol { display: inline-flex; align-items: center; gap: 6px; }
.vol button { min-width: 40px; }
.talk { min-height: 48px; padding: 0 18px; border-radius: 24px; touch-action: none; user-select: none; -webkit-user-select: none; }
.talk.on { background: var(--accent); border-color: var(--accent); color: var(--accent-text); }
.cam-banner .rec { width: 10px; height: 10px; border-radius: 50%; background: var(--danger); flex: none; animation: rec 1.4s ease-in-out infinite; }
@keyframes rec { 50% { opacity: .35; } }
.err-banner {
  background: color-mix(in srgb, var(--danger) 13%, var(--surface));
  border-color: color-mix(in srgb, var(--danger) 36%, transparent);
}
.ring {
  flex-wrap: wrap;
  background: color-mix(in srgb, var(--accent) 14%, var(--surface));
  border-color: color-mix(in srgb, var(--accent) 40%, transparent);
}
.ring span { flex: 1; min-width: 150px; font-weight: 600; }

main { flex: 1; min-height: 0; display: flex; flex-direction: column; }
main > :deep(*:not(.home):not(.cols)) { width: 100%; max-width: 860px; margin-left: auto; margin-right: auto; }

/* Мобильная нижняя панель */
.tabs {
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(0, 1fr);
  position: relative;
  border-top: 1px solid var(--line);
  padding: 4px 6px calc(4px + var(--safe-bottom));
  background: var(--surface);
  z-index: 5;
}
.nav-btn {
  border: 0;
  border-radius: 12px;
  background: transparent;
  box-shadow: none;
  padding: 6px 4px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  font-size: 11px;
  font-weight: 500;
  color: var(--muted);
  position: relative;
  min-height: 50px;
  min-width: 0;
}
.nav-btn .lbl { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; }
/* активная вкладка — иконка в «таблетке» и яркая подпись: видно с одного взгляда, где ты */
.nav-btn .icon {
  display: flex; align-items: center; justify-content: center;
  width: 56px; height: 30px; border-radius: 999px; transition: background-color var(--motion), color var(--motion);
}
.nav-btn.active { color: var(--text); font-weight: 650; }
.nav-btn.active .icon { background: color-mix(in srgb, var(--accent) 24%, var(--surface)); color: var(--accent); }
@media (hover: hover) { .nav-btn:hover:not(:disabled) { background: transparent; color: var(--text); } }
@media (hover: hover) { .nav-btn:hover:not(:disabled) .icon { background: var(--surface-2); } }
@media (hover: hover) { .nav-btn.active:hover:not(:disabled) .icon { background: color-mix(in srgb, var(--accent) 30%, var(--surface)); } }

.more {
  position: absolute;
  right: 10px;
  bottom: calc(100% + 8px);
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 210px;
  padding: 6px;
  border: 1px solid var(--line-strong);
  border-radius: 15px;
  background: var(--surface);
  box-shadow: var(--shadow-lg);
  z-index: 10;
}
.tabs .more button {
  border: 0; box-shadow: none; background: transparent;
  flex-direction: row; justify-content: flex-start; gap: 10px;
  font-size: 14.5px; min-height: 44px; padding: 8px 12px; border-radius: 10px; color: var(--text);
}
.tabs .more button:hover { background: var(--surface-2); }
.tabs .more button.active { color: var(--accent); background: var(--surface-2); font-weight: 600; }

.dot {
  position: absolute;
  top: 4px;
  left: calc(50% + 6px);
  background: var(--danger);
  color: var(--bg);
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  padding: 0 6px;
  line-height: 17px;
}

/* Десктопная боковая панель */
@media (min-width: 900px) {
  .shell { flex-direction: row; }
  .body { order: 0; }
  .mobile-only { display: none !important; }
  .desktop-only { display: inline; }

  .top { padding: 12px 22px; background: transparent; backdrop-filter: none; }
  .top-title { font-size: 17px; }

  .tabs {
    display: flex;
    flex-direction: column;
    width: 220px;
    flex: none;
    padding: 14px 10px calc(14px + var(--safe-bottom));
    gap: 3px;
    border-top: 0;
    border-right: 1px solid var(--line);
    background: color-mix(in srgb, var(--surface) 60%, var(--bg));
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 4px 8px 14px;
    margin-bottom: 4px;
    border-bottom: 1px solid var(--line);
  }
  .brand-meta { display: flex; flex-direction: column; min-width: 0; gap: 1px; }
  .brand-meta strong { font-size: 15px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  .nav-btn {
    flex-direction: row;
    justify-content: flex-start;
    gap: 11px;
    padding: 0 12px;
    min-height: 42px;
    font-size: 14px;
    border-radius: 10px;
  }
  .nav-btn.active {
    background: color-mix(in srgb, var(--accent) 14%, var(--surface-2));
    color: var(--accent);
  }
  .dot { position: static; margin-left: auto; }

  .side-logo { padding: 4px 8px 6px; opacity: 0.92; }
  .side-foot {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 6px;
    margin-top: auto;
    padding: 10px 6px 0;
    border-top: 1px solid var(--line);
  }
  .side-sub { display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 0 2px; }
  .mode-btn {
    justify-content: flex-start; gap: 8px; min-height: 34px; padding: 5px 10px;
    border-radius: 9px; background: color-mix(in srgb, var(--surface-2) 55%, transparent);
    border: 1px solid var(--line);
  }
  .spend b { color: var(--text); font-weight: 600; }
  .theme-btn { padding: 5px 9px; min-height: 32px; border-radius: 9px; color: var(--muted); }
}
</style>
