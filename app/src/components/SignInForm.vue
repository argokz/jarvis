<script setup lang="ts">
/**
 * Одна точка входа для всех: QR с экрана владельца, код из восьми знаков, ссылка-приглашение или токен
 * владельца — всё в одно поле. Адрес ядра человек не вводит: он зашит в QR и ссылку, а к коду
 * подставляется сам (на телефоне — ядро в tailnet, в браузере — то, откуда открыто приложение).
 */
import { onMounted, reactive, ref } from "vue";
import { defaultServer } from "../lib/config";
import { joinCode } from "../lib/invite";
import { connect, signInEntry, state } from "../lib/state";
import PairShow from "./PairShow.vue";
import QrScanner from "./QrScanner.vue";
import { isTv } from "../lib/tv";
import { deviceLabel } from "../lib/cameras";

const form = reactive({ server: state.conn.server || defaultServer(), entry: "" });
const scanning = ref(false);
// сканер — для телефона: на компьютере QR показывают, а не сканируют
const canScan = typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia
  && /Android|iPhone|iPad/i.test(navigator.userAgent) && !isTv();   // у телевизора камеры нет — только код
// пришли по ссылке-приглашению: адрес — тот, откуда открыта страница, код — из ссылки; входим сразу
onMounted(() => {
  const code = typeof location === "undefined" ? "" : joinCode(location.hash);
  if (!code) return;
  history.replaceState(null, "", location.pathname + location.search); // код одноразовый — убираем из адреса
  form.server = defaultServer();
  form.entry = code;
  void submit();
});
const error = ref("");
const busy = ref(false);

async function submit() {
  busy.value = true;
  error.value = "";
  try {
    error.value = await signInEntry(form.server, form.entry);
    if (!error.value) connect();
  } finally {
    busy.value = false;
  }
}

// без камеры (телевизор, компьютер): устройство показывает QR, телефон владельца его подтверждает
const showPair = !canScan;
const tv = isTv();
const myName = tv ? "Телевизор" : deviceLabel(navigator.userAgent, screen.width);
async function paired(token: string) {
  form.entry = token;
  await submit();
}

function scanned(text: string) {
  scanning.value = false;
  form.entry = text.trim();
  void submit();
}
</script>

<template>
  <PairShow v-if="showPair" :server="form.server" :name="myName" @token="paired" @server="(s) => (form.server = s)" />
  <form class="signin" @submit.prevent="submit">
    <QrScanner v-if="scanning" @found="scanned" @close="scanning = false" />
    <button v-else-if="canScan" class="primary scan" type="button" :disabled="busy" @click="scanning = true">
      📷 Сканировать QR
    </button>

    <label>
      <span>Или код с экрана владельца</span>
      <input
        v-model="form.entry" class="entry" placeholder="ABCD-EFGH" autocomplete="one-time-code"
        autocapitalize="characters" spellcheck="false" required
      />
    </label>
    <div v-if="error" class="err small" role="alert">{{ error }}</div>
    <button class="primary" :disabled="busy || !form.server.trim() || form.entry.replace(/[^a-z0-9]/gi, '').length < 8">
      {{ busy ? "Вхожу…" : "Войти" }}
    </button>
  </form>
</template>

<style scoped>
.signin { display: flex; flex-direction: column; gap: 12px; }
label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: var(--muted); }
.entry { font-size: 20px; letter-spacing: 2px; font-variant-numeric: tabular-nums; }
.err { color: var(--danger); }
button { min-height: 48px; }
.scan { font-size: 17px; }
</style>
