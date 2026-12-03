<script setup lang="ts">
/**
 * Добавить или поправить IP-камеру: название, адрес, логин, пароль, поток. «Проверить» берёт один кадр
 * с камеры — видно, что адрес и пароль верны, до сохранения. Пароль уходит только в ядро и обратно
 * не приходит: при правке пустое поле — «оставить прежний».
 */
import { computed, reactive, ref } from "vue";
import type { IpCamera, IpCameraForm } from "../lib/api";
import { api, state } from "../lib/state";

const props = defineProps<{ camera?: IpCamera | null }>();
const emit = defineEmits<{ done: []; cancel: [] }>();

const STREAMS = [
  { path: "/11", label: "Основной — чётче" },
  { path: "/12", label: "Облегчённый — быстрее по мобильной связи" },
];
const editing = computed(() => !!props.camera);
const form = reactive<IpCameraForm>({
  id: props.camera?.id,
  name: props.camera?.name ?? "",
  host: props.camera?.host ?? "",
  port: props.camera?.port ?? 554,
  path: props.camera?.path ?? "/11",
  user: props.camera?.user ?? "",
  password: "",
});
const custom = ref(!STREAMS.some((s) => s.path === form.path));
const preview = ref("");
const error = ref("");
const busy = ref<"" | "test" | "save">("");
const ready = computed(() => form.name.trim() && form.host.trim());

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

async function test() {
  busy.value = "test";
  error.value = "";
  preview.value = "";
  try {
    preview.value = (await api.cameraIpTest({ ...form })).preview;
  } catch (e) {
    error.value = message(e);
  } finally {
    busy.value = "";
  }
}

async function save() {
  busy.value = "save";
  error.value = "";
  try {
    state.cameras = await api.cameraIpSave({ ...form });
    emit("done");
  } catch (e) {
    error.value = message(e);
  } finally {
    busy.value = "";
  }
}
</script>

<template>
  <form class="ipform" @submit.prevent="save">
    <b>{{ editing ? `Камера «${camera?.name}»` : "Новая IP-камера" }}</b>
    <p class="small muted">
      Данные — из приложения камеры (CamPro и похожие: «Информация об устройстве»). Пароль хранится только
      в ядре на этом ПК и в приложение не возвращается.
    </p>
    <div class="grid2">
      <label>
        <span>Название</span>
        <input v-model="form.name" placeholder="Двор, Прихожая" maxlength="40" required />
      </label>
      <label>
        <span>Адрес камеры в сети</span>
        <input v-model="form.host" placeholder="192.168.0.93" inputmode="url" autocapitalize="off" spellcheck="false" required />
      </label>
      <label>
        <span>Логин</span>
        <input v-model="form.user" placeholder="admin" autocomplete="off" autocapitalize="off" spellcheck="false" />
      </label>
      <label>
        <span>Пароль</span>
        <input
          v-model="form.password" type="password" autocomplete="new-password"
          :placeholder="camera?.password_set ? 'задан — оставьте пустым, чтобы не менять' : 'пароль камеры'"
        />
      </label>
    </div>
    <div class="streams" role="radiogroup" aria-label="Поток">
      <label v-for="s in STREAMS" :key="s.path" class="radio">
        <input type="radio" name="stream" :checked="!custom && form.path === s.path" @change="(custom = false), (form.path = s.path)" />
        <span>{{ s.label }} <small class="muted">{{ s.path }}</small></span>
      </label>
      <label class="radio">
        <input type="radio" name="stream" :checked="custom" @change="custom = true" />
        <span>Свой путь и порт</span>
      </label>
    </div>
    <div v-if="custom" class="grid2">
      <label>
        <span>Путь потока RTSP</span>
        <input v-model="form.path" placeholder="/11" autocapitalize="off" spellcheck="false" />
      </label>
      <label>
        <span>Порт</span>
        <input v-model.number="form.port" type="number" min="1" max="65535" placeholder="554" />
      </label>
    </div>

    <div v-if="preview" class="preview"><img :src="preview" alt="Кадр с камеры" /><span class="small ok">✅ Камера отвечает</span></div>
    <div v-if="error" class="err small" role="alert">❌ {{ error }}</div>

    <div class="actions">
      <button type="button" :disabled="!ready || !!busy" @click="test">{{ busy === "test" ? "Проверяю…" : "Проверить" }}</button>
      <button class="primary" :disabled="!ready || !!busy">{{ busy === "save" ? "Сохраняю…" : editing ? "Сохранить" : "Добавить" }}</button>
      <button type="button" class="ghost" @click="emit('cancel')">Отмена</button>
    </div>
  </form>
</template>

<style scoped>
.ipform { display: flex; flex-direction: column; gap: 12px; }
.ipform p { margin: 0; }
.grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px 12px; }
label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: var(--muted); }
.streams { display: flex; flex-direction: column; gap: 2px; }
.radio { flex-direction: row; align-items: center; gap: 10px; min-height: 40px; color: var(--text); font-size: 14px; cursor: pointer; }
.radio input { width: auto; accent-color: var(--accent); }
.preview { display: flex; flex-direction: column; gap: 6px; }
.preview img { max-width: 100%; max-height: 220px; align-self: flex-start; border-radius: 10px; background: #000; }
.ok { color: var(--ok); }
.err { color: var(--danger); }
.actions { display: flex; flex-wrap: wrap; gap: 8px; }
</style>
