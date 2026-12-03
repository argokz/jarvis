<script setup lang="ts">
import { base as coreBase } from "../lib/config";
/**
 * Кого узнавать на камерах: Мама, Папа, кот Лаки, кот Смоки — по 3–5 фото. Здесь же — о ком присылать
 * уведомления и какие датчики присутствия Home Assistant смотрят в какие камеры.
 * Лица семьи — с их согласия; удалили — фото удалились из ядра.
 */
import { computed, onMounted, ref } from "vue";
import type { Person, PresenceSensor, SentrySettings } from "../lib/api";
import { api, state } from "../lib/state";
import Icon from "./Icon.vue";

const list = ref<Person[]>([]);
const sentry = ref<SentrySettings | null>(null);
const sensors = ref<PresenceSensor[]>([]);
const token = ref("");
const error = ref("");
const busy = ref("");
const form = ref({ name: "", kind: "person" });
const KIND: Record<string, string> = { person: "человек", cat: "кошка", dog: "собака" };
const base = () => coreBase(state.conn);
const photoUrl = (p: Person, f: string) =>
  `${base()}/people/${encodeURIComponent(p.id)}/photo/${encodeURIComponent(f)}?t=${token.value}`;
// камеры, на которые можно повесить датчик: IP-камеры и те, что пишутся
const cams = computed(() => (state.cameras?.sources ?? []).filter((s) => s.kind === "ip" || state.cameras?.record.includes(s.id)));

const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));

async function load() {
  try {
    const got = await api.people();
    list.value = got.people;
    sentry.value = got.sentry;
    token.value = (await api.recordingsToken()).token;
    sensors.value = (await api.sentrySensors()).sensors;
  } catch (e) {
    error.value = msg(e);
  }
}

async function add() {
  error.value = "";
  try {
    list.value = (await api.personAdd(form.value.name, form.value.kind)).people;
    form.value.name = "";
  } catch (e) {
    error.value = msg(e);
  }
}

function readFile(f: File): Promise<string> {
  return new Promise((ok, fail) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result));
    r.onerror = () => fail(r.error);
    r.readAsDataURL(f);
  });
}

async function upload(p: Person, e: Event) {
  const files = [...((e.target as HTMLInputElement).files ?? [])];
  (e.target as HTMLInputElement).value = "";
  busy.value = p.id;
  error.value = "";
  try {
    for (const f of files) list.value = (await api.personPhoto(p.id, await readFile(f))).people;
  } catch (err) {
    error.value = msg(err);
  } finally {
    busy.value = "";
  }
}

async function removePhoto(p: Person, f: string) {
  list.value = (await api.personPhotoRemove(p.id, f)).people;
}

async function remove(p: Person) {
  if (!confirm(`Удалить «${p.name}» и все фото?`)) return;
  list.value = (await api.personRemove(p.id)).people;
}

async function notify(p: Person, on: boolean) {
  list.value = (await api.personPatch(p.id, { notify: on })).people;
}

async function setSentry(patch: Partial<SentrySettings>) {
  sentry.value = await api.sentrySet(patch);
}

function linked(sensor: string, cam: string) {
  return sentry.value?.presence[sensor]?.includes(cam) ?? false;
}

async function link(sensor: string, cam: string, on: boolean) {
  const p = { ...(sentry.value?.presence ?? {}) };
  const set = new Set(p[sensor] ?? []);
  if (on) set.add(cam);
  else set.delete(cam);
  if (set.size) p[sensor] = [...set];
  else delete p[sensor];
  await setSentry({ presence: p });
}

onMounted(load);
</script>

<template>
  <div class="card people">
    <b class="title">Кого узнавать</b>
    <p class="small muted">
      Камера заметила движение — детектор на этом ПК смотрит, человек это, кошка или собака. Если добавить сюда
      фото (3–5 на каждого, разные ракурсы), ассистент узнает, кто именно, и пришлёт уведомление: «📹 Улица: Мама».
      Лица семьи — с их согласия.
    </p>
    <p v-if="sentry && !sentry.available" class="small err">Детектор на ПК не найден — распознавание выключено.</p>
    <div v-if="error" class="small err">❌ {{ error }}</div>

    <div v-for="p in list" :key="p.id" class="who">
      <div class="who-head">
        <b>{{ p.name }}</b> <span class="small muted">{{ KIND[p.kind] }}</span>
        <label class="small inline">
          <input type="checkbox" :checked="p.notify" @change="notify(p, ($event.target as HTMLInputElement).checked)" /> уведомлять
        </label>
        <button class="small danger" @click="remove(p)">Удалить</button>
      </div>
      <div class="photos">
        <span v-for="f in p.photos" :key="f" class="ph">
          <img :src="photoUrl(p, f)" alt="" loading="lazy" />
          <button class="x" :aria-label="`Удалить фото`" @click="removePhoto(p, f)"><Icon name="close" :size="12" /></button>
        </span>
        <label v-if="p.photos.length < 6" class="ph add" :class="{ busy: busy === p.id }">
          <input type="file" accept="image/*" multiple hidden @change="upload(p, $event)" />
          <Icon name="plus" :size="18" /><small>{{ busy === p.id ? "…" : "фото" }}</small>
        </label>
      </div>
      <p v-if="!p.photos.length" class="small muted">Добавьте фото — без них «{{ p.name }}» не узнать.</p>
    </div>

    <form class="row" @submit.prevent="add">
      <input v-model="form.name" placeholder="Мама, Лаки, Смоки" maxlength="30" aria-label="Имя" />
      <select v-model="form.kind" aria-label="Кто">
        <option value="person">человек</option>
        <option value="cat">кошка</option>
        <option value="dog">собака</option>
      </select>
      <button class="primary" :disabled="!form.name.trim()">Добавить</button>
    </form>

    <template v-if="sentry">
      <b class="small sub">Уведомления</b>
      <label class="inline"><input type="checkbox" :checked="sentry.notify_unknown" @change="setSentry({ notify_unknown: ($event.target as HTMLInputElement).checked })" /> о незнакомых людях</label>
      <label class="inline"><input type="checkbox" :checked="sentry.notify_animals" @change="setSentry({ notify_animals: ($event.target as HTMLInputElement).checked })" /> о животных без имени</label>
      <p class="small muted">Об одном и том же — не чаще раза в 10 минут. Машины и автобусы — только подписью у события.</p>

      <template v-if="sensors.length">
        <b class="small sub">Датчики присутствия</b>
        <p class="small muted">Сработал датчик — отмеченные камеры сразу делают кадр, и ассистент смотрит, кто там (даже если человек почти не двигается).</p>
        <div v-for="s in sensors" :key="s.id" class="sensor">
          <span><b>{{ s.name }}</b> <small class="muted">{{ s.state === "on" ? "кто-то есть" : "пусто" }}</small></span>
          <label v-for="c in cams" :key="c.id" class="inline small">
            <input type="checkbox" :checked="linked(s.id, c.id)" @change="link(s.id, c.id, ($event.target as HTMLInputElement).checked)" /> {{ c.name }}
          </label>
          <span v-if="!cams.length" class="small muted">Сначала включите запись камеры или добавьте IP-камеру.</span>
        </div>
      </template>
    </template>
  </div>
</template>

<style scoped>
.card { padding: 14px 16px; border-radius: var(--radius); background: var(--surface); border: 1px solid var(--line); }
.people { display: flex; flex-direction: column; gap: 10px; }
.people p { margin: 0; }
.title { font-size: 16px; }
.sub { margin-top: 6px; }
.err { color: var(--danger); }
.who { display: flex; flex-direction: column; gap: 6px; padding-top: 8px; border-top: 1px solid var(--line); }
.who-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.who-head .danger { margin-left: auto; }
.photos { display: flex; gap: 6px; flex-wrap: wrap; }
.ph { position: relative; width: 64px; height: 64px; border-radius: 10px; overflow: hidden; background: var(--surface-2); flex: none; }
.ph img { width: 100%; height: 100%; object-fit: cover; }
.ph .x { position: absolute; top: 2px; right: 2px; width: 22px; height: 22px; min-height: 0; padding: 0; border-radius: 50%; background: rgb(0 0 0 / 0.55); color: #fff; border: 0; }
.add { display: flex; flex-direction: column; align-items: center; justify-content: center; cursor: pointer; color: var(--muted); border: 1px dashed var(--line-strong); }
.add.busy { opacity: 0.6; }
.row { display: flex; gap: 8px; flex-wrap: wrap; }
.row input { flex: 1 1 160px; }
.row select { width: auto; }
.inline { display: inline-flex; align-items: center; gap: 8px; min-height: 36px; cursor: pointer; }
.sensor { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 14px; padding: 6px 0; }
</style>
