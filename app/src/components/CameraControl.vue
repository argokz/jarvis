<script setup lang="ts">
/** Настройки IP-камеры прямо из приложения: ночная подсветка, переворот, яркость, перезагрузка. */
import { onMounted, ref } from "vue";
import type { CameraControlState } from "../lib/api";
import { api } from "../lib/state";
import PtzPad from "./PtzPad.vue";

const props = defineProps<{ id: string; name: string }>();
const st = ref<CameraControlState | null>(null);
const error = ref("");
const busy = ref(false);
const note = ref("");
const IR = [
  { v: "auto", label: "Авто" },
  { v: "open", label: "Всегда вкл" },
  { v: "close", label: "Выкл" },
];

const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));

async function load() {
  try {
    st.value = await api.cameraControl(props.id);
  } catch (e) {
    error.value = msg(e);
  }
}

async function set(key: string, value?: string | number | boolean) {
  busy.value = true;
  error.value = "";
  note.value = "";
  try {
    const res = await api.cameraControlSet(props.id, key, value);
    if (res.rebooting) note.value = "Камера перезагружается — около минуты без видео.";
    else st.value = res;
  } catch (e) {
    error.value = msg(e);
  } finally {
    busy.value = false;
  }
}

function reboot() {
  if (confirm(`Перезагрузить камеру «${props.name}»? Около минуты не будет видео и записи.`)) void set("reboot");
}

onMounted(load);
</script>

<template>
  <div class="ctl">
    <div v-if="error" class="err small">❌ {{ error }}</div>
    <template v-if="st">
      <PtzPad :id="id" />
      <div class="row">
        <span class="small muted lbl">Ночная подсветка</span>
        <div class="seg" role="radiogroup" aria-label="Ночная подсветка">
          <button
            v-for="o in IR" :key="o.v" type="button" role="radio" :aria-checked="st.infrared === o.v"
            :class="{ on: st.infrared === o.v }" :disabled="busy" @click="set('infrared', o.v)"
          >{{ o.label }}</button>
        </div>
      </div>
      <label class="row check">
        <input type="checkbox" :checked="st.flip" :disabled="busy" @change="set('flip', ($event.target as HTMLInputElement).checked)" />
        <span>Перевернуть изображение</span>
      </label>
      <label class="row check">
        <input type="checkbox" :checked="st.mirror" :disabled="busy" @change="set('mirror', ($event.target as HTMLInputElement).checked)" />
        <span>Отразить по горизонтали</span>
      </label>
      <label class="row">
        <span class="small muted lbl">Яркость {{ st.brightness }}</span>
        <input
          type="range" min="0" max="255" :value="st.brightness" :disabled="busy"
          @change="set('brightness', Number(($event.target as HTMLInputElement).value))"
        />
      </label>
      <button type="button" class="small danger reboot" :disabled="busy" @click="reboot">Перезагрузить камеру</button>
      <div v-if="note" class="small">{{ note }}</div>
    </template>
    <div v-else-if="!error" class="small muted">Спрашиваю камеру…</div>
  </div>
</template>

<style scoped>
.ctl { display: flex; flex-direction: column; gap: 8px; padding: 10px 0 4px; }
.row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.lbl { min-width: 130px; }
.check { min-height: 40px; cursor: pointer; }
.row input[type="range"] { flex: 1; min-width: 160px; accent-color: var(--accent); }
.seg { display: inline-flex; gap: 4px; padding: 3px; border-radius: 12px; background: var(--surface-2); }
.seg button { border: 0; box-shadow: none; background: transparent; padding: 6px 12px; border-radius: 9px; font-size: 13.5px; color: var(--muted); }
.seg button.on { background: var(--surface); color: var(--text); font-weight: 600; box-shadow: var(--shadow-sm); }
.reboot { align-self: flex-start; }
.err { color: var(--danger); }
</style>
