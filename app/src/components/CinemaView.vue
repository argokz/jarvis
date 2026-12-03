<script setup lang="ts">
/**
 * Кино: что идёт на телевизоре, на какой серии остановились (журнал ведёт ядро само), «Продолжить на ТВ»,
 * советы, новинки Иви и список «Хочу посмотреть». Всё это же — голосом: «продолжи сериал», «посоветуй фильм».
 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import type { WatchItem, WatchShow, WatchState } from "../lib/api";
import { api } from "../lib/state";
import Icon from "./Icon.vue";

const st = ref<WatchState | null>(null);
const busy = ref("");
const note = ref("");
const wish = ref("");
const newKind = ref<"movie" | "series">("series");
const fresh = ref<WatchItem[] | null>(null);
const showDone = ref(false);
let timer: ReturnType<typeof setInterval> | undefined;

const KIND: Record<string, string> = { series: "сериал", movie: "фильм", "": "" };
const watching = computed(() => (st.value?.shows ?? []).filter((s) => s.status === "watching"));
const done = computed(() => (st.value?.shows ?? []).filter((s) => s.status !== "watching"));

function hms(sec: number | null | undefined) {
  const s = Math.floor(sec ?? 0);
  const mm = `${Math.floor((s % 3600) / 60)}`.padStart(s >= 3600 ? 2 : 1, "0");
  return (s >= 3600 ? `${Math.floor(s / 3600)}:` : "") + `${mm}:${String(s % 60).padStart(2, "0")}`;
}
function where(s: { season?: number | null; episode?: number | null; position?: number; duration?: number | null }) {
  const p = [];
  if (s.season) p.push(`${s.season} сезон`);
  if (s.episode) p.push(`${s.episode} серия`);
  if (s.position) p.push(hms(s.position) + (s.duration ? ` из ${hms(s.duration)}` : ""));
  return p.join(" · ") || "место не запомнилось";
}
const ago = (ts: number) => new Date(ts * 1000).toLocaleString("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const behind = (s: WatchShow) =>
  s.kind === "series" && s.last && s.season && s.episode && (s.last[0] > s.season || (s.last[0] === s.season && s.last[1] > s.episode));
const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));

async function act<T>(key: string, fn: () => Promise<T>): Promise<T | undefined> {
  busy.value = key;
  note.value = "";
  try {
    const r = await fn();
    const text = (r as { text?: string } | undefined)?.text;
    if (text) note.value = text;
    if (r && typeof r === "object" && "shows" in (r as object)) st.value = r as unknown as WatchState;
    return r;
  } catch (e) {
    note.value = msg(e);
  } finally {
    busy.value = "";
  }
}

const load = async () => {
  try {
    st.value = await api.watchState();
  } catch (e) {
    note.value = msg(e);
  }
};
const resume = (s: WatchShow) => act("go" + s.key, () => api.watchContinue(s.key));
const open = (it: { title: string; ivi_id: number | null }) => act("open" + it.title, () => api.watchOpen(it.title, it.ivi_id));
const remember = (it: WatchItem) => act("rem" + it.title, () => api.watchList({ title: it.title, ivi_id: it.ivi_id, on: true }));
async function recommend() {
  const r = await act("rec", () => api.watchRecommend(wish.value.trim()));
  if (r && st.value) st.value.recs = r;
}
async function loadNew(kind: "movie" | "series") {
  newKind.value = kind;
  const r = await act("new", () => api.watchNew(kind));
  fresh.value = r?.items ?? [];
}

onMounted(async () => {
  await act("refresh", () => api.watchRefresh());
  if (!st.value) await load();
  timer = setInterval(load, 15000);
});
onUnmounted(() => clearInterval(timer));
</script>

<template>
  <div class="page scroll cinema">
    <div v-if="st && !st.enabled" class="card small muted">
      Телевизор не подключён по ADB — история не ведётся. Укажите адрес в Настройках → «Адрес телевизора для ADB».
    </div>

    <div v-if="st?.now" class="card now">
      <img v-if="st.now.poster" :src="st.now.poster" alt="" class="poster" />
      <span v-else class="poster ph"><Icon name="film" :size="28" /></span>
      <div class="info">
        <small class="muted">{{ st.now.state === "playing" ? "Сейчас на ТВ" : "На паузе" }} · {{ st.now.app }}</small>
        <b class="title">{{ st.now.title || "Что-то без названия" }}</b>
        <span v-if="st.now.title" class="muted">{{ where(st.now) }}</span>
      </div>
    </div>

    <div v-if="note" class="card small note">{{ note }}</div>

    <section class="card">
      <div class="head"><b>Продолжить</b><small class="muted">где остановились — запоминаю сам</small></div>
      <p v-if="!watching.length" class="small muted">
        Пока пусто. Включите фильм или сериал на телевизоре — в Иви, Кинопоиске, Lampa, Qino — и он появится здесь и в Obsidian
        (папка «Кино»). Голосом: «продолжи сериал», «на какой серии остановились».
      </p>
      <div class="shows">
        <div v-for="s in watching" :key="s.key" class="show">
          <img v-if="s.poster" :src="s.poster" alt="" class="poster" loading="lazy" />
          <span v-else class="poster ph"><Icon name="film" :size="22" /></span>
          <div class="info">
            <b class="title">{{ s.title }}</b>
            <span class="small">{{ where(s) }}</span>
            <small class="muted">{{ s.app }} · {{ ago(s.updated) }}</small>
            <small v-if="behind(s)" class="fresh">Вышло до {{ s.last![0] }} сезона, {{ s.last![1] }} серии</small>
          </div>
          <div class="btns">
            <button class="primary small" :disabled="busy === 'go' + s.key" @click="resume(s)"><Icon name="play" :size="14" /> На ТВ</button>
            <button class="ghost small" title="Досмотрели" @click="act('st', () => api.watchStatus(s.key, 'finished'))">✓</button>
          </div>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="head"><b>Что посмотреть</b></div>
      <form class="row" @submit.prevent="recommend">
        <input v-model="wish" placeholder="Пожелание: комедия на вечер, старое доброе, как «Шерлок»…" aria-label="Пожелание" />
        <button class="primary" :disabled="busy === 'rec'">{{ busy === "rec" ? "Подбираю…" : "Подобрать" }}</button>
      </form>
      <div v-if="st?.recs.items.length" class="items">
        <small class="muted">Подобрано {{ ago(st.recs.ts) }}{{ st.recs.wish ? ` · «${st.recs.wish}»` : "" }}</small>
        <div v-for="it in st.recs.items" :key="it.title" class="item">
          <img v-if="it.poster" :src="it.poster" alt="" class="poster" loading="lazy" />
          <span v-else class="poster ph"><Icon name="film" :size="22" /></span>
          <div class="info">
            <b class="title">{{ it.title }}</b>
            <small class="muted">{{ [KIND[it.kind], it.year, it.rating ? `★ ${it.rating}` : ""].filter(Boolean).join(" · ") }}</small>
            <span class="small">{{ it.why }}</span>
          </div>
          <div class="btns">
            <button v-if="it.ivi_id" class="small" @click="open(it)"><Icon name="play" :size="14" /> На ТВ</button>
            <button class="ghost small" title="Хочу посмотреть" @click="remember(it)">＋</button>
          </div>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="head">
        <b>Новинки Иви</b>
        <div class="chips">
          <button class="chip" :class="{ on: fresh && newKind === 'series' }" @click="loadNew('series')">Сериалы</button>
          <button class="chip" :class="{ on: fresh && newKind === 'movie' }" @click="loadNew('movie')">Фильмы</button>
        </div>
      </div>
      <p v-if="busy === 'new'" class="small muted">Смотрю…</p>
      <div v-else-if="fresh" class="grid">
        <div v-for="it in fresh" :key="it.title" class="tile">
          <img v-if="it.poster" :src="it.poster" alt="" loading="lazy" />
          <span v-else class="ph"><Icon name="film" :size="22" /></span>
          <b class="tt">{{ it.title }}</b>
          <small class="muted">{{ it.year }} · ★ {{ it.rating }}</small>
          <div class="btns">
            <button class="small" @click="open(it)">На ТВ</button>
            <button class="ghost small" title="Хочу посмотреть" @click="remember(it)">＋</button>
          </div>
        </div>
        <p v-if="!fresh.length" class="small muted">Новинок с хорошим рейтингом нет.</p>
      </div>
    </section>

    <section v-if="st?.list.length" class="card">
      <div class="head"><b>Хочу посмотреть</b></div>
      <div v-for="w in st.list" :key="w.key" class="item">
        <img v-if="w.poster" :src="w.poster" alt="" class="poster sm" loading="lazy" />
        <div class="info"><b class="title">{{ w.title }}</b><small class="muted">{{ KIND[w.kind] }}</small></div>
        <div class="btns">
          <button class="small" @click="open(w)"><Icon name="play" :size="14" /> На ТВ</button>
          <button class="ghost small" title="Убрать" @click="act('unl', () => api.watchList({ key: w.key, on: false }))">✕</button>
        </div>
      </div>
    </section>

    <section v-if="done.length" class="card">
      <button class="head linkish" @click="showDone = !showDone"><b>Досмотрели и бросили · {{ done.length }}</b><span>{{ showDone ? "▴" : "▾" }}</span></button>
      <template v-if="showDone">
        <div v-for="s in done" :key="s.key" class="item">
          <div class="info"><b class="title">{{ s.title }}</b><small class="muted">{{ where(s) }} · {{ ago(s.updated) }}</small></div>
          <div class="btns">
            <button class="ghost small" @click="act('st', () => api.watchStatus(s.key, 'watching'))">Вернуть</button>
            <button class="ghost small" title="Забыть" @click="act('st', () => api.watchStatus(s.key, 'forget'))">✕</button>
          </div>
        </div>
      </template>
    </section>
  </div>
</template>

<style scoped>
.cinema { padding: 16px; display: flex; flex-direction: column; gap: 14px; }
.card { padding: 14px 16px; border-radius: var(--radius); background: var(--surface); border: 1px solid var(--line); display: flex; flex-direction: column; gap: 10px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.linkish { background: transparent; border: 0; box-shadow: none; padding: 0; width: 100%; text-align: left; }
.now { flex-direction: row; align-items: center; gap: 14px; border-color: var(--accent); }
.note { color: var(--muted); }
.poster { width: 64px; height: 92px; border-radius: 10px; object-fit: cover; flex: none; background: var(--surface-2); }
.poster.sm { width: 40px; height: 58px; }
.ph { display: flex; align-items: center; justify-content: center; color: var(--muted); background: var(--surface-2); }
.info { display: flex; flex-direction: column; gap: 3px; min-width: 0; flex: 1; }
.title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.now .title { font-size: 18px; }
.shows, .items { display: flex; flex-direction: column; gap: 10px; }
.show, .item { display: flex; align-items: center; gap: 12px; }
.btns { display: flex; gap: 6px; flex: none; }
.fresh { color: var(--accent); font-weight: 600; }
.row { display: flex; gap: 8px; }
.row input { flex: 1; min-width: 0; }
.chips { display: flex; gap: 6px; }
.chip { min-height: 34px; padding: 0 14px; border-radius: 17px; font-size: 13.5px; }
.chip.on { border-color: var(--accent); color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, var(--surface)); }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 12px; }
.tile { display: flex; flex-direction: column; gap: 4px; }
.tile img, .tile .ph { width: 100%; aspect-ratio: 2 / 3; object-fit: cover; border-radius: 10px; }
.tt { font-size: 13.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tile .btns button { flex: 1; }
@media (max-width: 520px) {
  .show, .item { flex-wrap: wrap; }
  .show .btns, .item .btns { width: 100%; justify-content: flex-end; }
}
</style>
