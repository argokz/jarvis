<script setup lang="ts">
/**
 * Вход без клавиатуры (телевизор, компьютер): устройство показывает QR и код, владелец сканирует его в Jarvis
 * на телефоне («Доступ» → «Подключить устройство по QR») и подтверждает. Устройство само забирает свой токен.
 * QR меняется каждые пять минут; токен в QR не попадает — только одноразовый код.
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import { Api } from "../lib/api";
import { pairLink } from "../lib/invite";
import { qrSvg } from "../lib/qr";

const props = defineProps<{ server: string; name: string }>();
const emit = defineEmits<{ (e: "token", token: string): void; (e: "server", server: string): void }>();

const code = ref("");
const error = ref("");
const fix = ref(false);
const draft = ref(props.server);
let secret = "";
let expires = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
let stopped = false;

const api = () => new Api(() => ({ server: props.server.trim(), token: "" }));
const qr = computed(() => (code.value ? qrSvg(pairLink(props.server.trim(), code.value)) : null));

async function start() {
  try {
    const r = await api().pairStart(props.name);
    [code.value, secret, expires, error.value] = [r.code, r.secret, r.expires * 1000, ""];
  } catch (e) {
    code.value = "";
    error.value = `Нет связи с ядром (${props.server || "адрес не задан"}): ${e instanceof Error ? e.message : String(e)}`;
  }
}

async function tick() {
  if (stopped) return;
  try {
    if (!secret || Date.now() > expires - 5000) await start();
    else {
      const r = await api().pairPoll(secret);
      if (r.state === "approved" && r.token) {
        stopped = true;
        emit("token", r.token);
        return;
      }
      if (r.state === "expired") secret = "";
    }
  } catch {
    /* сеть моргнула — следующая попытка через пару секунд */
  }
  timer = setTimeout(tick, error.value ? 8000 : 2000);
}

function save() {
  emit("server", draft.value.trim().replace(/\/+$/, ""));
  fix.value = false;
  secret = "";
  clearTimeout(timer);
  timer = setTimeout(tick, 100);
}

onMounted(() => void tick());
onUnmounted(() => {
  stopped = true;
  clearTimeout(timer);
});
</script>

<template>
  <div class="pair">
    <div v-if="qr" class="qr-box">
      <svg :viewBox="qr.viewBox" width="220" height="220" role="img" aria-label="QR-код для подключения">
        <rect width="100%" height="100%" fill="#ffffff" />
        <path :d="qr.path" fill="#000000" />
      </svg>
    </div>
    <div class="text">
      <b>Войти с телефона</b>
      <span class="small muted">В Jarvis на телефоне: «Настройки» → «Доступ» → «📷 Подключить устройство по QR». Наведите на QR
        или введите код:</span>
      <span v-if="code" class="code">{{ code }}</span>
      <span v-if="code" class="small muted">Жду подтверждения…</span>
      <span v-if="error" class="small err" role="alert">{{ error }}</span>
      <button v-if="error && !fix" type="button" class="small ghost" @click="fix = true">Изменить адрес ядра</button>
      <form v-if="fix" class="fix" @submit.prevent="save">
        <input v-model="draft" placeholder="http://192.168.0.37:8010" aria-label="Адрес ядра" />
        <button class="small primary">Сохранить</button>
      </form>
    </div>
  </div>
</template>

<style scoped>
.pair { display: flex; gap: 20px; align-items: center; flex-wrap: wrap; padding: 14px; border-radius: var(--radius);
  border: 1px solid var(--line); background: var(--surface); }
.qr-box { padding: 8px; border-radius: 12px; background: #fff; line-height: 0; }
.text { display: flex; flex-direction: column; gap: 6px; flex: 1; min-width: 200px; }
.code { font-size: 30px; font-weight: 700; letter-spacing: 3px; font-variant-numeric: tabular-nums; }
.err { color: var(--danger); }
.fix { display: flex; gap: 8px; }
.fix input { flex: 1; min-width: 0; }
</style>
