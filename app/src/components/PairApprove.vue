<script setup lang="ts">
/**
 * Подключить устройство по QR с его экрана (телевизор, компьютер): сканируем или вводим код, выбираем,
 * кем войдёт устройство, и подтверждаем. Устройство забирает свой токен само — на телефоне ничего не остаётся.
 */
import { ref } from "vue";
import type { Role } from "../lib/api";
import { pairCode } from "../lib/invite";
import { api } from "../lib/state";
import QrScanner from "./QrScanner.vue";

const emit = defineEmits<{ (e: "done"): void }>();
const canScan = typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia;
const scanning = ref(false);
const typed = ref("");
const found = ref<{ code: string; name: string } | null>(null);
const name = ref("");
const role = ref<Role>("owner");
const note = ref("");
const busy = ref(false);
const ROLES: { id: Role; label: string; hint: string }[] = [
  { id: "owner", label: "Как я", hint: "всё, что можно владельцу: дом, кино, разговор с ассистентом" },
  { id: "resident", label: "Жилец", hint: "дом и сценарии, без разговора с ассистентом и настроек" },
  { id: "simple", label: "Простой", hint: "крупные плитки и кнопка «Позвать»" },
];

async function look(text: string) {
  scanning.value = false;
  note.value = "";
  const code = pairCode(text);
  if (!code) {
    note.value = "Это не QR подключения: на устройстве должен быть экран «Войти с телефона».";
    return;
  }
  busy.value = true;
  try {
    const info = await api.pairInfo(code);
    found.value = { code, name: info.name };
    name.value = info.name;
  } catch (e) {
    note.value = e instanceof Error ? e.message : String(e);
  } finally {
    busy.value = false;
  }
}

async function approve() {
  if (!found.value) return;
  busy.value = true;
  try {
    const r = await api.pairApprove(found.value.code, name.value.trim(), role.value);
    note.value = `✅ «${r.name}» подключено — через пару секунд оно войдёт само.`;
    found.value = null;
    typed.value = "";
    emit("done");
  } catch (e) {
    note.value = `❌ ${e instanceof Error ? e.message : e}`;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="pair">
    <QrScanner v-if="scanning" @found="look" @close="scanning = false" />
    <template v-else-if="!found">
      <button v-if="canScan" class="primary" :disabled="busy" @click="scanning = true">📷 Подключить устройство по QR</button>
      <form class="row" @submit.prevent="look(typed)">
        <input v-model="typed" placeholder="Код с экрана устройства: ABCD-EFGH" aria-label="Код с экрана устройства"
               autocapitalize="characters" spellcheck="false" />
        <button :disabled="busy || typed.replace(/[^a-z0-9]/gi, '').length < 8">Найти</button>
      </form>
      <span class="small muted">Телевизор или компьютер без входа показывает QR «Войти с телефона» — наведите на него камеру.</span>
    </template>
    <div v-else class="confirm">
      <b>Подключить «{{ found.name }}»?</b>
      <input v-model="name" maxlength="40" aria-label="Как назвать устройство" />
      <div class="roles">
        <button v-for="r in ROLES" :key="r.id" type="button" class="chip" :class="{ on: role === r.id }" @click="role = r.id">{{ r.label }}</button>
      </div>
      <span class="small muted">{{ ROLES.find((r) => r.id === role)?.hint }}</span>
      <div class="row">
        <button class="primary" :disabled="busy || !name.trim()" @click="approve">Подключить</button>
        <button class="ghost" @click="found = null">Отмена</button>
      </div>
    </div>
    <span v-if="note" class="small" role="status">{{ note }}</span>
  </div>
</template>

<style scoped>
.pair, .confirm { display: flex; flex-direction: column; gap: 8px; }
.row { display: flex; gap: 8px; }
.row input { flex: 1; min-width: 0; }
.roles { display: flex; gap: 6px; flex-wrap: wrap; }
.chip { min-height: 36px; padding: 0 14px; border-radius: 18px; }
.chip.on { border-color: var(--accent); color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, var(--surface)); }
</style>
