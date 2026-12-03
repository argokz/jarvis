<script setup lang="ts">
/**
 * Экран входа — единственная точка входа: QR или код с экрана владельца («Настройки → Доступ для остальных»),
 * а владелец — ещё и токеном в то же поле. На ПК владельца — вход настройками этой машины в одно касание.
 */
import { adoptLocal, connect, state } from "../lib/state";
import { desktop } from "../lib/desktop";
import { isTv } from "../lib/tv";

const tv = isTv();
import SignInForm from "./SignInForm.vue";
import Logo from "./Logo.vue";

async function local() {
  if (await adoptLocal(true)) connect();
}
</script>

<template>
  <div class="signin-page scroll">
    <div class="box">
      <h1 class="title"><Logo :size="44" alive /></h1>
      <p v-if="tv" class="muted">Отсканируйте этот QR телефоном, на котором Jarvis уже открыт, — телевизор войдёт сам.</p>
      <p v-else class="muted">
        Отсканируйте QR или введите код с экрана владельца: «Настройки» → «Доступ для остальных».
        Это ваш телефон — там же «📱 Подключить мой телефон».
      </p>
      <div v-if="state.error" class="err small" role="alert">{{ state.error }}</div>
      <SignInForm />
      <button v-if="desktop.present && !desktop.mobile" class="small" @click="local">Это компьютер владельца</button>
    </div>
  </div>
</template>

<style scoped>
.signin-page { height: 100%; display: flex; justify-content: center; padding: calc(32px + var(--safe-top)) 16px calc(32px + var(--safe-bottom)); }
.box { width: 100%; max-width: 420px; display: flex; flex-direction: column; gap: 14px; }
.title { margin: 8px 0 6px; }
p { margin: 0; }
.err { color: var(--danger); }
</style>
