<script setup lang="ts">
/**
 * Доступ для остальных (только владелец): пригласить человека или устройство кодом и забрать доступ.
 * Код живёт десять минут и показывается один раз; в ядре хранится только его хэш.
 */
import { computed, onMounted, onUnmounted, reactive, ref } from "vue";
import type { AccessList, Invite, Role } from "../lib/api";
import { api, state } from "../lib/state";
import { time } from "../lib/format";
import { inviteBase, inviteLink } from "../lib/invite";
import { qrSvg } from "../lib/qr";
import { TAILNET_SERVER } from "../lib/config";
import PairApprove from "./PairApprove.vue";

const BASE_KEY = "jarvis.invite_base";
function savedBase(): string {
  try {
    return localStorage.getItem(BASE_KEY) ?? "";
  } catch {
    return "";
  }
}
// адрес, по которому ядро видно с других устройств; запоминается, если владелец его поправил
// с ПК ядро открыто как 127.0.0.1 — для телефона подставляем адрес в tailnet, чтобы QR был сразу
const base = ref(inviteBase(state.conn.server, savedBase()) || TAILNET_SERVER);
function saveBase() {
  try {
    localStorage.setItem(BASE_KEY, base.value.trim());
  } catch {
    /* не критично */
  }
}
const link = computed(() => (invite.value && base.value.trim() ? inviteLink(base.value.trim(), invite.value.code) : ""));
const qr = computed(() => (link.value ? qrSvg(link.value) : null));
const copied = ref(false);
async function copy() {
  try {
    await navigator.clipboard.writeText(link.value);
    copied.value = true;
    setTimeout(() => (copied.value = false), 2000);
  } catch {
    note.value = "Скопировать не получилось — выделите ссылку и скопируйте вручную.";
  }
}

const list = ref<AccessList | null>(null);
const invite = ref<Invite | null>(null);
const form = reactive({ name: "", role: "resident" as Role });
const note = ref("");
const busy = ref(false);
const now = ref(Date.now() / 1000);
let tick: ReturnType<typeof setInterval> | undefined;

const ROLE_TEXT: Record<string, string> = {
  resident: "Жилец — весь дом, сценарии, будильники; без разговора с ассистентом и настроек",
  simple: "Простой — крупные плитки устройств с 🎙 и кнопка «Позвать»: гости, дети, планшет на стене",
};
const left = computed(() => {
  if (!invite.value) return "";
  const s = Math.max(0, Math.round(invite.value.expires - now.value));
  return s ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : "срок вышел";
});
const seen = (ts: number) => (now.value - ts < 120 ? "сейчас в сети" : `был ${time(ts)}`);

async function load() {
  try {
    list.value = await api.access();
  } catch (e) {
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
  }
}
async function make() {
  busy.value = true;
  note.value = "";
  try {
    invite.value = await api.invite(form.name.trim(), form.role);
    form.name = "";
    await load();
  } catch (e) {
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
  } finally {
    busy.value = false;
  }
}
/** Свой телефон владельца: код на тот же доступ, что у владельца, но со своим токеном — его можно забрать. */
async function ownPhone() {
  busy.value = true;
  note.value = "";
  try {
    invite.value = await api.invite("Телефон владельца", "owner");
    await load();
  } catch (e) {
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
  } finally {
    busy.value = false;
  }
}
async function revoke(id: number, name: string) {
  if (!confirm(`Забрать доступ у «${name}»? Устройство отключится сразу.`)) return;
  try {
    await api.revoke(id);
    note.value = `Доступ у «${name}» забран.`;
  } catch (e) {
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
  }
  await load();
}
async function cancelAll() {
  await api.cancelInvites();
  invite.value = null;
  await load();
}
onMounted(() => {
  void load();
  tick = setInterval(() => (now.value = Date.now() / 1000), 1000);
});
onUnmounted(() => clearInterval(tick));
</script>

<template>
  <div class="card access">
    <b>Подключить устройство</b>

    <div class="own">
      <button class="primary" :disabled="busy" @click="ownPhone">📱 Подключить мой телефон</button>
      <span class="small muted">Появятся QR и код на 10 минут. В приложении Jarvis на телефоне отсканируйте QR или
        введите код — телефон войдёт как вы, владелец, со всеми правами. Ключ у телефона свой: забрать его можно
        ниже, главный токен на телефон не попадает.</span>
    </div>

    <div class="own">
      <PairApprove @done="load" />
    </div>

    <details class="others">
      <summary class="small">Пригласить другого человека — жилец или простой профиль</summary>
      <form class="row" @submit.prevent="make">
        <input v-model="form.name" placeholder="Кому: «Маша», «Планшет на кухне»" maxlength="40" aria-label="Кому выдать доступ" />
        <select v-model="form.role" aria-label="Роль">
          <option value="resident">жилец</option>
          <option value="simple">простой</option>
        </select>
        <button class="primary" :disabled="busy || !form.name.trim()">Выдать код</button>
      </form>
      <div class="small muted">{{ ROLE_TEXT[form.role] }}</div>
    </details>

    <div v-if="invite" class="invite" role="status">
      <div class="small muted">Код для «{{ invite.name }}» · осталось {{ left }}</div>
      <div v-if="invite.role === 'owner'" class="small">
        На телефоне: включите Tailscale, откройте Jarvis → «📷 Сканировать QR» и наведите на этот QR. Или введите код.
      </div>
      <div class="code" aria-label="Код приглашения">{{ invite.code }}</div>
      <details class="small muted base">
        <summary>Адрес ядра в QR: {{ base || "не указан" }}</summary>
        <input v-model="base" placeholder="https://имя-пк.tailnet.ts.net" inputmode="url" aria-label="Адрес ядра для других устройств" @change="saveBase" />
      </details>
      <div v-if="link" class="link-wrap">
        <div v-if="qr" class="qr-box" title="Наведите камеру телефона для входа">
          <svg :viewBox="qr.viewBox" width="164" height="164" role="img" aria-label="QR-код для входа с телефона">
            <rect width="100%" height="100%" fill="#ffffff" />
            <path :d="qr.path" fill="#000000" />
          </svg>
        </div>
        <div class="link">
          <code class="url">{{ link }}</code>
          <button class="small" @click="copy">{{ copied ? "Скопировано" : "Копировать ссылку" }}</button>
        </div>
      </div>
      <div v-else class="small muted">Укажите адрес, по которому ядро видно с телефона (Tailscale: README, «Доступ с
        телефона»), — появится ссылка для входа в одно касание.</div>
      <button class="small" @click="invite = null">Скрыть код</button>
    </div>
    <div v-if="note" class="small" role="status">{{ note }}</div>

    <div v-if="list">
      <div v-for="u in list.users" :key="u.id" class="user">
        <div class="what">
          <div>{{ u.name }} <span class="badge">{{ list.roles[u.role] ?? u.role }}</span></div>
          <div class="small muted">{{ seen(u.last_seen) }} · выдан {{ time(u.created) }}</div>
        </div>
        <button class="small danger" @click="revoke(u.id, u.name)">Забрать</button>
      </div>
      <div v-if="!list.users.length" class="small muted">Доступ пока никому не выдан.</div>
      <div v-if="list.pending.length" class="pending small muted">
        Ждут ввода кода: {{ list.pending.map((p) => p.name).join(", ") }}
        <button class="small" @click="cancelAll">Отменить коды</button>
      </div>
      <div v-if="list.simple_token" class="small muted">
        Ещё в .env задан общий токен простого профиля (JARVIS_SIMPLE_TOKEN): его забирают, удалив строку из .env.
      </div>
    </div>
  </div>
</template>

<style scoped>
.access { display: flex; flex-direction: column; gap: 10px; }
.row { display: flex; flex-wrap: wrap; gap: 8px; }
.others { display: flex; flex-direction: column; gap: 8px; }
.others summary { cursor: pointer; color: var(--muted); }
.others[open] > * + * { margin-top: 8px; }
.own { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; }
.row input { flex: 1; min-width: 180px; }
select { font: inherit; color: inherit; background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 8px 10px; min-height: 44px; }
.invite { display: flex; flex-direction: column; gap: 6px; padding: 12px; border-radius: 12px; background: var(--surface-2); border: 1px solid var(--accent); }
.code { font-size: 32px; font-weight: 700; letter-spacing: 4px; font-variant-numeric: tabular-nums; user-select: all; }
.user { display: flex; align-items: center; gap: 8px; padding: 8px 0; border-top: 1px solid var(--line); }
.what { flex: 1; min-width: 0; }
.pending { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding-top: 8px; border-top: 1px solid var(--line); }
button.danger { color: var(--danger); }
code { font-size: 12px; overflow-wrap: anywhere; }
.base { display: flex; flex-direction: column; gap: 4px; }
.link-wrap { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
.qr-box { padding: 6px; border-radius: 10px; background: #ffffff; border: 1px solid var(--line); line-height: 0; }
.link { flex: 1; min-width: 200px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.url { flex: 1; min-width: 200px; user-select: all; }
</style>
