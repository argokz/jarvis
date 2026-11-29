<script setup lang="ts">
/** Вход по коду от владельца: адрес ядра и код из восьми знаков. Код меняется на постоянный токен этого устройства. */
import { onMounted, reactive, ref } from "vue";
import { defaultServer } from "../lib/config";
import { joinCode } from "../lib/invite";
import { connect, signIn, state } from "../lib/state";

const form = reactive({ server: state.conn.server || defaultServer(), code: "" });
// пришли по ссылке-приглашению: адрес — тот, откуда открыта страница, код — из ссылки; входим сразу
onMounted(() => {
  const code = typeof location === "undefined" ? "" : joinCode(location.hash);
  if (!code) return;
  history.replaceState(null, "", location.pathname + location.search); // код одноразовый — убираем из адреса
  form.server = defaultServer();
  form.code = code;
  void submit();
});
const error = ref("");
const busy = ref(false);

async function submit() {
  busy.value = true;
  error.value = "";
  try {
    error.value = await signIn(form.server, form.code);
    if (!error.value) connect();
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <form class="signin" @submit.prevent="submit">
    <label>
      <span>Адрес ядра</span>
      <input v-model="form.server" placeholder="https://pc.tailnet.ts.net" autocomplete="url" inputmode="url" required />
    </label>
    <label>
      <span>Код от владельца</span>
      <input
        v-model="form.code" class="code" placeholder="ABCD-EFGH" maxlength="12" autocomplete="one-time-code"
        autocapitalize="characters" spellcheck="false" required
      />
    </label>
    <div v-if="error" class="err small" role="alert">{{ error }}</div>
    <button class="primary" :disabled="busy || !form.server.trim() || form.code.replace(/[^a-z0-9]/gi, '').length < 8">
      {{ busy ? "Вхожу…" : "Войти" }}
    </button>
  </form>
</template>

<style scoped>
.signin { display: flex; flex-direction: column; gap: 12px; }
label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: var(--muted); }
.code { font-size: 22px; letter-spacing: 3px; text-transform: uppercase; font-variant-numeric: tabular-nums; }
.err { color: var(--danger); }
button { min-height: 48px; }
</style>
