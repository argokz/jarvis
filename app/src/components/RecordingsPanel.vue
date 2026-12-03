<script setup lang="ts">
import { base as coreBase } from "../lib/config";
/**
 * Записи IP-камер: камера и день → события движения с кадрами и записи по 10 минут. Нажали событие —
 * запись открывается с этого места (чуть раньше). «Сводка» — что происходило за сутки, глазами ассистента.
 * <video>/<img> не умеют заголовок Authorization: берём у ядра короткий ключ на 15 минут.
 */
import { computed, onMounted, ref, watch } from "vue";
import type { RecEvent, RecSegment, Recordings } from "../lib/api";
import { byHour, clock, gb, kindOf, segmentFor, span, today, type RecKind } from "../lib/recordings";
import { api, state } from "../lib/state";
import Icon from "./Icon.vue";

const data = ref<Recordings | null>(null);
const camera = ref("");
const day = ref(today());
const token = ref("");
const tokenUntil = ref(0);
const error = ref("");
const playing = ref<{ seg: RecSegment; offset: number; title: string } | null>(null);
const video = ref<HTMLVideoElement | null>(null);
const summary = ref("");
const summarizing = ref(false);
const showAll = ref(false);
const filter = ref<RecKind | "all">("people");
const sendNote = ref("");
const sending = ref("");

const FILTERS: { id: RecKind | "all"; label: string }[] = [
  { id: "people", label: "Люди" },
  { id: "animals", label: "Животные" },
  { id: "vehicles", label: "Машины" },
  { id: "all", label: "Всё движение" },
];

const base = () => coreBase(state.conn);   // дома — напрямую по Wi-Fi
const used = computed(() => data.value?.cameras[0]);
const events = computed(() => [...(data.value?.events ?? [])].reverse()); // свежие — сверху
const counts = computed(() => {
  const c: Record<string, number> = { people: 0, animals: 0, vehicles: 0, motion: 0, all: events.value.length };
  for (const e of events.value) c[kindOf(e)]++;
  return c;
});
const filtered = computed(() => (filter.value === "all" ? events.value : events.value.filter((e) => kindOf(e) === filter.value)));
const shown = computed(() => (showAll.value ? filtered.value : filtered.value.slice(0, 40)));
const hours = computed(() => byHour(shown.value));

async function toTelegram(ids: string[], label: string) {
  sending.value = label;
  sendNote.value = "";
  try {
    const r = await api.recordingsSend(ids.slice(0, 10));
    sendNote.value = `✅ В Telegram ушло кадров: ${r.sent}`;
  } catch (e) {
    sendNote.value = `❌ ${e instanceof Error ? e.message : e}`;
  } finally {
    sending.value = "";
  }
}

async function key(): Promise<string> {
  if (!token.value || Date.now() / 1000 > tokenUntil.value - 60) {
    const got = await api.recordingsToken();
    token.value = got.token;
    tokenUntil.value = Date.now() / 1000 + got.ttl;
  }
  return token.value;
}

const snaps = ref<string[]>([]);
const snapOpen = ref("");
const snapUrl = (f: string) =>
  `${base()}/recordings/snapshot/${encodeURIComponent(camera.value)}/${encodeURIComponent(f)}?t=${token.value}`;
const snapTime = (f: string) => `${f.slice(6, 8)}.${f.slice(4, 6)} ${f.slice(9, 11)}:${f.slice(11, 13)}`;

async function load() {
  error.value = "";
  try {
    data.value = await api.recordings(camera.value, day.value);
    camera.value = data.value.camera;
    await key();
    snaps.value = camera.value ? (await api.recordingsSnapshots(camera.value)).files : [];
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  }
}

const thumb = (e: RecEvent) => `${base()}/recordings/thumb/${encodeURIComponent(e.id)}?t=${token.value}`;
const media = (s: RecSegment) =>
  `${base()}/recordings/media/${encodeURIComponent(camera.value)}/${encodeURIComponent(s.file)}?t=${token.value}`;

async function play(seg: RecSegment, offset = 0, title = "") {
  await key();
  playing.value = { seg, offset, title: title || `${clock(seg.start)}–${clock(seg.end)}` };
}

function openEvent(e: RecEvent) {
  const hit = segmentFor(data.value?.segments ?? [], e.start);
  if (!hit) {
    error.value = "Запись этого момента уже удалена (место под записи ограничено) или ещё не готова.";
    return;
  }
  void play(hit.seg, hit.offset, `Движение в ${clock(e.start)}`);
}

function seek() {
  if (video.value && playing.value) video.value.currentTime = playing.value.offset;
}

async function makeSummary() {
  summarizing.value = true;
  try {
    summary.value = (await api.recordingsSummary()).text;
  } catch (e) {
    summary.value = `❌ ${e instanceof Error ? e.message : e}`;
  } finally {
    summarizing.value = false;
  }
}

watch([camera, day], () => void load());
onMounted(load);
</script>

<template>
  <div class="card rec">
    <div class="rec-head">
      <b>Записи</b>
      <select v-if="(data?.cameras.length ?? 0) > 1" v-model="camera" aria-label="Камера">
        <option v-for="c in data?.cameras" :key="c.id" :value="c.id">{{ c.name }}</option>
      </select>
      <input v-model="day" type="date" :max="today()" aria-label="День" class="day" />
      <button class="small" title="Обновить" aria-label="Обновить" @click="load"><Icon name="refresh" :size="15" /></button>
    </div>

    <p v-if="!data?.cameras.length" class="small muted">
      Добавьте IP-камеру выше — запись начнётся сама: круглосуточно, по 10 минут, старое удаляется при нехватке места.
    </p>
    <template v-else>
      <p class="small muted">
        {{ used?.state }} · занято {{ gb(used?.used ?? 0) }} из {{ gb(used?.cap ?? 0) }} ·
        событий за день: {{ data?.events.length ?? 0 }}
      </p>
      <div v-if="error" class="err small">{{ error }}</div>

      <div v-if="playing" class="player" role="dialog" aria-modal="true" :aria-label="`Запись ${playing.title}`" @click.self="playing = null">
        <div class="player-top">
          <b class="small">{{ playing.title }}</b>
          <button class="ghost small" aria-label="Закрыть запись" @click="playing = null"><Icon name="close" :size="16" /></button>
        </div>
        <video
          ref="video" :key="playing.seg.file + playing.offset" :src="media(playing.seg)" controls autoplay playsinline
          @loadedmetadata="seek"
        ></video>
      </div>

      <div class="sum">
        <button class="small" :disabled="summarizing" @click="makeSummary">
          <Icon name="sparkles" :size="15" /> {{ summarizing ? "Смотрю кадры…" : "Сводка за сутки" }}
        </button>
        <span class="small muted">Утром сводка приходит сама.</span>
      </div>
      <pre v-if="summary || data?.summary?.text" class="summary">{{ summary || data?.summary?.text }}</pre>

      <div class="filters" role="tablist" aria-label="Что показывать">
        <button v-for="f in FILTERS" :key="f.id" type="button" class="chip" :class="{ on: filter === f.id }"
                role="tab" :aria-selected="filter === f.id" @click="filter = f.id; showAll = false">
          {{ f.label }} <small>{{ counts[f.id] }}</small>
        </button>
      </div>
      <div v-if="filtered.length" class="send-row">
        <button class="small" :disabled="!!sending" @click="toTelegram(filtered.filter((e) => e.thumb).slice(0, 10).map((e) => e.id), 'all')">
          📤 {{ sending === "all" ? "Отправляю…" : "Последние 10 — в Telegram" }}
        </button>
        <span v-if="sendNote" class="small" role="status">{{ sendNote }}</span>
      </div>

      <template v-if="filtered.length">
        <section v-for="[hour, list] in hours" :key="hour" class="hour">
          <b class="small sub">{{ hour }} · {{ list.length }}</b>
          <div class="events">
            <div v-for="e in list" :key="e.id" class="ev" :class="kindOf(e)">
              <button type="button" class="ev-open" :aria-label="`Запись в ${clock(e.start)}`" @click="openEvent(e)">
                <img v-if="e.thumb && token" :src="thumb(e)" alt="" loading="lazy" />
                <span v-else class="noimg"><Icon name="camera" :size="20" /></span>
                <span class="ev-text">
                  <b>{{ clock(e.start) }}</b> <small class="muted">{{ span(e) }}</small>
                  <small v-if="e.who?.length" class="who">{{ e.who.join(", ") }}</small>
                  <small v-else-if="e.labels?.length" class="lab">{{ e.labels.join(", ") }}</small>
                  <small v-else class="muted lab">движение</small>
                  <small v-if="e.reason && e.reason !== 'движение'" class="muted">{{ e.reason }}</small>
                  <small v-if="e.note" class="note">{{ e.note }}</small>
                </span>
              </button>
              <button v-if="e.thumb" type="button" class="ghost small tg" :disabled="!!sending"
                      :aria-label="`Отправить кадр ${clock(e.start)} в Telegram`" @click="toTelegram([e.id], e.id)">
                {{ sending === e.id ? "…" : "📤" }}
              </button>
            </div>
          </div>
        </section>
      </template>
      <p v-else-if="events.length" class="small muted">
        {{ filter === "people" ? "Людей за этот день камера не видела." : "Таких событий за этот день нет." }}
        Всего движений: {{ events.length }} — «Всё движение».
      </p>
      <p v-else class="small muted">Движения за этот день не было.</p>
      <button v-if="filtered.length > 40 && !showAll" class="small" @click="showAll = true">Показать все ({{ filtered.length }})</button>

      <template v-if="snaps.length">
        <b class="small sub">Снимки</b>
        <div class="snaps">
          <a v-for="f in snaps.slice(0, 12)" :key="f" :href="snapUrl(f)" target="_blank" rel="noopener" class="snap" @click.prevent="snapOpen = snapOpen === f ? '' : f">
            <img :src="snapUrl(f)" alt="" loading="lazy" /><small>{{ snapTime(f) }}</small>
          </a>
        </div>
        <img v-if="snapOpen" :src="snapUrl(snapOpen)" :alt="`Снимок ${snapTime(snapOpen)}`" class="snap-big" @click="snapOpen = ''" />
      </template>

      <details class="segs">
        <summary class="small">Вся запись за день — {{ data?.segments.length ?? 0 }} фрагментов по 10 минут</summary>
        <div class="seg-list">
          <button v-for="s in data?.segments ?? []" :key="s.file" class="small" @click="play(s)">
            {{ clock(s.start) }}<span v-if="s.live" class="live">● идёт</span>
          </button>
        </div>
      </details>
    </template>
  </div>
</template>

<style scoped>
.card { padding: 14px 16px; border-radius: var(--radius); background: var(--surface); border: 1px solid var(--line); }
.rec { display: flex; flex-direction: column; gap: 10px; }
.rec p { margin: 0; }
.rec-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.rec-head b { margin-right: auto; font-size: 16px; }
.rec-head select, .day { width: auto; padding: 6px 10px; }
.err { color: var(--danger); }
/* запись — поверх экрана, где бы в списке ни нажали (раньше открывалась вверху панели, вне видимости) */
.player { position: fixed; inset: 0; z-index: 60; display: flex; flex-direction: column; gap: 8px; justify-content: center;
  padding: calc(10px + var(--safe-top)) 10px calc(10px + var(--safe-bottom)); background: rgb(0 0 0 / 0.94); color: #fff; }
.player-top { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.player-top button { color: #fff; min-width: 44px; min-height: 44px; }
.player video { width: 100%; max-height: calc(100% - 60px); object-fit: contain; border-radius: 8px; background: #000; }
.sum { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.summary { margin: 0; white-space: pre-wrap; font: inherit; font-size: 14px; padding: 10px 12px; border-radius: 10px; background: var(--surface-2); }
.sub { margin-top: 4px; }
.events { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px; }
.filters { display: flex; gap: 6px; flex-wrap: wrap; }
.chip { min-height: 34px; padding: 0 12px; border-radius: 17px; }
.chip small { color: var(--muted); margin-left: 2px; }
.chip.on { border-color: var(--accent); color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, var(--surface)); }
.send-row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.hour { display: flex; flex-direction: column; gap: 6px; }
.ev { position: relative; display: flex; flex-direction: column; border-radius: 12px; overflow: hidden; border: 1px solid var(--line); }
.ev.people { border-color: color-mix(in srgb, var(--accent) 60%, var(--line)); }
.ev-open { display: flex; flex-direction: column; align-items: stretch; padding: 0; text-align: left; border: 0; border-radius: 0; }
.tg { position: absolute; top: 4px; right: 4px; min-height: 30px; padding: 0 8px; background: color-mix(in srgb, #000 45%, transparent); color: #fff; border-radius: 8px; }
.ev img, .noimg { width: 100%; aspect-ratio: 16 / 9; object-fit: cover; background: #000; display: flex; align-items: center; justify-content: center; color: var(--muted); }
.ev-text { display: flex; flex-wrap: wrap; gap: 2px 6px; align-items: baseline; padding: 6px 8px 8px; }
.who { flex-basis: 100%; color: var(--accent); font-weight: 650; font-size: 12.5px; }
.lab { flex-basis: 100%; color: var(--text); font-size: 12px; }
.note { flex-basis: 100%; color: var(--text); font-size: 12px; line-height: 1.3; }
.snaps { display: grid; grid-template-columns: repeat(auto-fill, minmax(110px, 1fr)); gap: 6px; }
.snap { display: flex; flex-direction: column; gap: 2px; color: var(--muted); text-decoration: none; }
.snap img { width: 100%; aspect-ratio: 16 / 9; object-fit: cover; border-radius: 8px; background: #000; }
.snap-big { width: 100%; border-radius: 10px; cursor: zoom-out; }
.segs summary { cursor: pointer; color: var(--muted); }
.seg-list { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.live { color: var(--danger); margin-left: 4px; font-size: 11px; }
</style>
