<script setup lang="ts">
import { computed, reactive, ref } from "vue";
import { Api } from "../lib/api";
import { desktop } from "../lib/desktop";
import {
  adoptLocal, api, connect, newSession, setDeviceRoom, setNotify, setStealthNotify, setTheme, signOut, state, updateConn,
} from "../lib/state";
import type { ThemeMode } from "../lib/tokens";
import AccessView from "./AccessView.vue";
import CodeSettings from "./CodeSettings.vue";
import CoreSettings from "./CoreSettings.vue";
import Icon, { type IconName } from "./Icon.vue";

const emit = defineEmits<{ saved: [] }>();
const props = defineProps<{ tokenOnly?: boolean }>();
const form = reactive({ ...state.conn });
const check = ref("");
const busy = ref(false);

const THEMES: { id: ThemeMode; label: string; icon: IconName }[] = [
  { id: "dark", label: "Тёмная", icon: "moon" },
  { id: "light", label: "Светлая", icon: "sun" },
  { id: "auto", label: "Системная", icon: "auto" },
];
const roomSuggestions = computed(() => {
  const fromHome = (state.home?.areas ?? []).filter(Boolean);
  return [...new Set([...fromHome, "Кабинет", "Гостиная", "Спальня", "Кухня", "Прихожая"])];
});

async function save() {
  busy.value = true;
  check.value = "Проверяю…";
  try {
    const probe = new Api(() => form);
    await probe.health();
    const who = await probe.me();
    check.value = who.role === "owner" ? "✅ Подключено." : `✅ Подключено: ${who.user}.`;
    updateConn(form);
    emit("saved");
  } catch (e) {
    check.value = `❌ ${e instanceof Error ? e.message : e}`;
  } finally {
    busy.value = false;
  }
}

async function local() {
  if (await adoptLocal(true)) {
    Object.assign(form, state.conn);
    connect();
    check.value = "✅ Адрес и токен взяты из .env этого компьютера.";
    emit("saved");
  } else {
    check.value = "❌ Не нашёл настройки на этом компьютере: нужен файл ~/.config/jarvis/env — ссылка на .env ядра.";
  }
}

async function reset() {
  await newSession();
  check.value = "Начат новый разговор. Память в vault сохранена.";
}
</script>

<template>
  <div class="page scroll cols">
    <div v-if="!props.tokenOnly" class="card form">
      <b>Оформление</b>
      <span class="small muted">Палитра сохраняется для этого устройства с проверкой читаемости текста.</span>
      <div class="theme-seg" role="radiogroup" aria-label="Тема оформления">
        <button
          v-for="t in THEMES" :key="t.id" type="button" role="radio" :aria-checked="state.theme === t.id"
          :class="{ on: state.theme === t.id }" @click="setTheme(t.id)"
        >
          <Icon :name="t.icon" :size="16" />
          <span>{{ t.label }}</span>
        </button>
      </div>
      <label v-if="state.notifyBridge" class="stealth-row">
        <input type="checkbox" :checked="state.notifyOn" @change="setNotify(($event.target as HTMLInputElement).checked)" />
        <span>Уведомления на этом устройстве — камеры, будильники, подтверждения, даже когда приложение закрыто</span>
      </label>
      <button v-if="state.notifyBridge && state.notifyOn" type="button" class="small notify-test" @click="api.notifyTest()">Проверить уведомление</button>
      <label class="stealth-row">
        <input
          type="checkbox"
          :checked="state.stealthNotify"
          @change="setStealthNotify(($event.target as HTMLInputElement).checked)"
        />
        <span>Не разворачивать окно поверх экрана на будильник и подтверждение (показывать системное уведомление)</span>
      </label>
      <label>
        <span>Комната этого устройства (для голосовых команд без названия комнаты)</span>
        <input
          :value="state.deviceRoom"
          list="jarvis-room-options"
          placeholder="Например: Кабинет, Гостиная, Спальня (пусто — не привязано)"
          maxlength="60"
          @change="setDeviceRoom(($event.target as HTMLInputElement).value)"
        />
        <datalist id="jarvis-room-options">
          <option v-for="r in roomSuggestions" :key="r" :value="r" />
        </datalist>
      </label>
    </div>

    <div v-if="!props.tokenOnly && state.role !== 'owner' && state.role !== 'guest'" class="card form">
      <b>Вы вошли как {{ state.user || "гость" }}</b>
      <span class="small muted">Ядро: {{ state.conn.server }}. Доступ выдал владелец — он же может его забрать.</span>
      <button @click="signOut">Выйти на этом устройстве</button>
    </div>

    <AccessView v-if="!props.tokenOnly && state.role === 'owner' && state.conn.token" />
    <CoreSettings v-if="!props.tokenOnly && state.role === 'owner' && state.conn.token" />
    <CodeSettings v-if="!props.tokenOnly && state.role === 'owner' && state.conn.token" />

    <!-- одно место для подключения этого устройства; телефоны и других людей подключают выше, кодом и QR -->
    <details v-if="props.tokenOnly || state.role === 'owner'" class="card form conn" :open="props.tokenOnly">
      <summary><b>Это устройство: подключение к ядру</b> <span class="small muted">{{ state.conn.server }}</span></summary>
      <form class="form" @submit.prevent="save">
      <label>
        <span>Адрес ядра</span>
        <input v-model="form.server" placeholder="https://pc.tailnet.ts.net" autocomplete="url" inputmode="url" />
      </label>
      <label>
        <span>Токен (JARVIS_API_TOKEN)</span>
        <input v-model="form.token" type="password" autocomplete="current-password" />
      </label>
      <button class="primary" :disabled="busy || !form.server || !form.token">Сохранить и подключиться</button>
      <button v-if="desktop.present" type="button" :disabled="busy" @click="local">Взять настройки с этого компьютера</button>
      <div v-if="check" class="small">{{ check }}</div>
      </form>
    </details>

    <div v-if="!props.tokenOnly && state.role === 'owner'" class="card form">
      <b>Разговор</b>
      <p class="small muted">Сессия общая для всех устройств. Новый разговор не стирает память в vault.</p>
      <button :disabled="!state.conn.token" @click="reset">Начать новый разговор</button>
    </div>

    <div v-if="!props.tokenOnly && state.role === 'owner'" class="card small">
      <b>Подсказки</b>
      <ul class="muted">
        <li>С телефона удобнее всего через Tailscale: <code>tailscale serve</code> даёт HTTPS-адрес ядра.</li>
        <li>Микрофон в браузере работает только по HTTPS или на localhost; в приложении — всегда.</li>
        <li>Push-уведомления — приложение ntfy, подписка на тему из NTFY_TOPIC (работает без Google-сервисов).</li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.form { display: flex; flex-direction: column; gap: 12px; }
.conn summary { cursor: pointer; display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; }
p { margin: 0; }
label { display: flex; flex-direction: column; gap: 5px; font-size: 13px; color: var(--muted); }
.notify-test { align-self: flex-start; }
label.stealth-row { flex-direction: row; align-items: center; gap: 10px; cursor: pointer; color: var(--text); padding-top: 2px; }
ul { padding-left: 18px; margin: 6px 0 0; display: flex; flex-direction: column; gap: 4px; }
code { font-size: 12px; padding: 1px 5px; border-radius: 5px; background: var(--surface-2); }
.theme-seg {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
  padding: 4px;
  border-radius: 12px;
  background: var(--surface-2);
  border: 1px solid var(--line);
}
.theme-seg button {
  border: 0;
  box-shadow: none;
  background: transparent;
  border-radius: 9px;
  min-height: 38px;
  font-size: 13.5px;
  color: var(--muted);
}
.theme-seg button.on {
  background: var(--surface);
  color: var(--text);
  font-weight: 600;
  box-shadow: var(--shadow-sm);
}
</style>
