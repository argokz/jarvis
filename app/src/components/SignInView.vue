<script setup lang="ts">
/** Экран входа: у устройства нет действующего доступа. Владелец выдаёт код в «Настройки → Доступ для остальных». */
import { ref } from "vue";
import { adoptLocal, connect, state } from "../lib/state";
import { desktop } from "../lib/desktop";
import SignInForm from "./SignInForm.vue";
import SettingsView from "./SettingsView.vue";

const owner = ref(false);
async function local() {
  if (await adoptLocal(true)) connect();
}
</script>

<template>
  <div class="signin-page scroll">
    <div class="box">
      <h2>Jarvis</h2>
      <p class="muted">Попросите владельца выдать код: «Настройки» → «Доступ для остальных».</p>
      <div v-if="state.error" class="err small" role="alert">{{ state.error }}</div>
      <SignInForm />
      <div class="alt">
        <button v-if="desktop.present" class="small" @click="local">Это компьютер владельца</button>
        <button class="small" @click="owner = !owner">{{ owner ? "Скрыть" : "Я владелец: войти токеном" }}</button>
      </div>
      <SettingsView v-if="owner" class="owner" token-only @saved="owner = false" />
    </div>
  </div>
</template>

<style scoped>
.signin-page { height: 100%; display: flex; justify-content: center; padding: 32px 16px; }
.box { width: 100%; max-width: 420px; display: flex; flex-direction: column; gap: 14px; }
h2 { margin: 0; font-size: 26px; }
p { margin: 0; }
.err { color: var(--danger); }
.alt { display: flex; flex-wrap: wrap; gap: 8px; }
.owner { padding: 0; }
</style>
