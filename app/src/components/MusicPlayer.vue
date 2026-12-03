<script setup lang="ts">
/**
 * Большой плеер, как в Яндекс Музыке: крупная обложка, перемотка ползунком, повтор и перемешивание,
 * «волна по треку», текст песни и очередь (включить любой трек, убрать), где играть и громкость.
 */
import { computed, ref, watch } from "vue";
import { api } from "../lib/state";
import { act, big, control, like, mmss, music, playStation, queue } from "../lib/musicStore";
import Icon from "./Icon.vue";

import { deviceId } from "../lib/cameras";

const ICONS: Record<string, string> = { pc: "💻", tv: "📺", station: "🔊" };
const me = `dev:${deviceId()}`;
const places = computed(() => st.value?.places ?? [{ id: "pc", name: "Компьютер" }]);
const outs = computed(() => new Set(st.value?.outputs ?? ["pc"]));
const icon = (id: string) => ICONS[id] ?? (id === me ? "📱" : "📲");

/** Включить или убрать место; играет сразу везде, где отмечено (последнее не убирается). */
function togglePlace(id: string) {
  const next = new Set(outs.value);
  if (next.has(id)) {
    if (next.size === 1) return;
    next.delete(id);
  } else next.add(id);
  void act("out", () => api.musicOutputs([...next]));
}
const REPEAT_NEXT = { off: "all", all: "one", one: "off" } as const;

const panel = ref<"cover" | "lyrics" | "queue">("cover");
const lyrics = ref<{ ref: string; text: string } | null>(null);
const drag = ref<number | null>(null); // пока тянут ползунок — показываем, куда, а не где сейчас

const st = computed(() => music.st);
const t = computed(() => st.value?.track ?? null);
const pos = computed(() => drag.value ?? st.value?.position ?? 0);
const upcoming = computed(() => (st.value?.queue ?? []).filter((q) => q.i >= (st.value?.index ?? 0)));
const played = computed(() => (st.value?.queue ?? []).filter((q) => q.i < (st.value?.index ?? 0)));

async function loadLyrics() {
  const ref = t.value?.ref;
  if (!ref || lyrics.value?.ref === ref) return;
  lyrics.value = { ref, text: "…" };
  lyrics.value = await api.musicLyrics(ref).catch(() => ({ ref, text: "" }));
}
watch(() => [panel.value, t.value?.ref], () => panel.value === "lyrics" && loadLyrics());

function seek(e: Event) {
  const target = Number((e.target as HTMLInputElement).value);
  drag.value = null;
  if (st.value) void control("seek", target - st.value.position);
}
</script>

<template>
  <div class="player" role="dialog" aria-modal="true" aria-label="Плеер">
    <header>
      <button class="icon-btn" aria-label="Свернуть" @click="music.player = false">⌄</button>
      <small class="muted ttl">{{ st?.now || "Музыка" }}</small>
      <button class="icon-btn" :class="{ on: panel === 'queue' }" aria-label="Очередь" @click="panel = panel === 'queue' ? 'cover' : 'queue'">☰</button>
    </header>

    <div class="body">
      <div v-if="panel === 'cover'" class="art">
        <img v-if="t?.cover" :src="big(t.cover, '600x600')" alt="" />
        <Icon v-else name="music" :size="64" />
      </div>
      <div v-else-if="panel === 'lyrics'" class="lyrics scroll">
        <p v-if="lyrics?.text === '…'" class="muted">Загружаю текст…</p>
        <p v-else-if="!lyrics?.text" class="muted">У этой песни нет текста в Яндекс Музыке.</p>
        <pre v-else>{{ lyrics.text }}</pre>
      </div>
      <div v-else class="queue scroll">
        <div class="q-tools">
          <b>Очередь</b>
          <small v-if="st?.endless" class="muted">волна — подбирается сама</small>
          <button class="small" @click="queue({ action: 'shuffle' })">🔀 Перемешать</button>
        </div>
        <div v-for="q in upcoming" :key="q.i" class="q" :class="{ now: q.i === st?.index }">
          <button class="q-main" @click="q.i !== st?.index && queue({ action: 'jump', index: q.i })">
            <img v-if="q.cover" :src="q.cover" alt="" loading="lazy" /><span v-else class="ph"></span>
            <span class="txt"><span>{{ q.title || q.label }}</span><small class="muted">{{ q.artist }}</small></span>
            <small v-if="q.duration" class="muted">{{ mmss(q.duration) }}</small>
          </button>
          <button v-if="q.i !== st?.index" class="icon-btn" aria-label="Убрать из очереди" @click="queue({ action: 'remove', index: q.i })">✕</button>
        </div>
        <template v-if="played.length">
          <small class="muted hist">Уже играло</small>
          <div v-for="q in played.slice().reverse()" :key="q.i" class="q past">
            <button class="q-main" @click="queue({ action: 'jump', index: q.i })">
              <img v-if="q.cover" :src="q.cover" alt="" loading="lazy" /><span v-else class="ph"></span>
              <span class="txt"><span>{{ q.title || q.label }}</span><small class="muted">{{ q.artist }}</small></span>
            </button>
          </div>
        </template>
      </div>

      <div class="meta">
        <div class="names">
          <b class="title">{{ t?.title ?? "Ничего не играет" }}</b>
          <span class="muted">{{ t?.artist ?? "" }}</span>
        </div>
        <button v-if="t" class="icon-btn heart" :class="{ on: t.liked }" :aria-label="t.liked ? 'Убрать из «Мне нравится»' : 'Мне нравится'" @click="like(t)">
          {{ t.liked ? "♥" : "♡" }}
        </button>
      </div>

      <div v-if="t?.duration" class="seek">
        <input type="range" min="0" :max="Math.floor(t.duration)" step="1" :value="Math.floor(pos)" aria-label="Перемотка"
               @input="drag = Number(($event.target as HTMLInputElement).value)" @change="seek" />
        <div class="times muted"><small>{{ mmss(pos) }}</small><small>−{{ mmss(Math.max(0, t.duration - pos)) }}</small></div>
      </div>

      <div class="controls">
        <button class="icon-btn" aria-label="Не нравится" title="Не нравится — больше не предлагать" :disabled="!t" @click="t && act('dislike', () => api.musicDislike(t!.ref))">👎</button>
        <button class="round" aria-label="Предыдущий" :disabled="!t" @click="control('previous')">⏮</button>
        <button class="primary round big" :aria-label="st?.state === 'playing' ? 'Пауза' : 'Играть'" :disabled="!t" @click="control('toggle')">
          {{ st?.state === "playing" ? "⏸" : "▶" }}
        </button>
        <button class="round" aria-label="Следующий" :disabled="!t" @click="control('next')">⏭</button>
        <button class="icon-btn" :class="{ on: st?.repeat && st.repeat !== 'off' }" :aria-label="`Повтор: ${st?.repeat ?? 'off'}`"
                :title="st?.repeat === 'one' ? 'Повтор трека' : st?.repeat === 'all' ? 'Повтор очереди' : 'Без повтора'"
                @click="queue({ action: 'repeat', mode: REPEAT_NEXT[st?.repeat ?? 'off'] })">{{ st?.repeat === "one" ? "🔂" : "🔁" }}</button>
      </div>

      <div class="extras">
        <button class="chip" :class="{ on: panel === 'lyrics' }" :disabled="!t" @click="panel = panel === 'lyrics' ? 'cover' : 'lyrics'">💬 Текст</button>
        <button class="chip" :disabled="!t" @click="t && playStation(`track:${t.ref.split(':')[0]}`, `Волна по треку «${t.title}»`)">〰 Волна по треку</button>
        <button class="chip" :class="{ on: panel === 'queue' }" @click="panel = panel === 'queue' ? 'cover' : 'queue'">☰ Очередь</button>
      </div>

      <div class="vol">
        <button class="icon-btn" :aria-label="st?.muted ? 'Включить звук' : 'Без звука'" @click="act('mute', () => api.musicVolume({ muted: !st?.muted }))">
          {{ st?.muted ? "🔇" : "🔊" }}
        </button>
        <input type="range" min="0" max="100" step="5" :value="st?.level ?? 100" aria-label="Громкость музыки"
               @change="act('vol', () => api.musicVolume({ level: Number(($event.target as HTMLInputElement).value) }))" />
        <small class="muted">{{ st?.level ?? 100 }}%</small>
      </div>
      <div class="outs" role="group" aria-label="Где играть">
        <small class="muted wide">Где играть — можно сразу в нескольких местах</small>
        <button v-for="p in places" :key="p.id" type="button" class="chip" :aria-pressed="outs.has(p.id)"
                :class="{ on: outs.has(p.id) }" @click="togglePlace(p.id)">
          {{ icon(p.id) }} {{ p.id === me ? "Это устройство" : p.name }}
        </button>
        <button v-if="st?.state !== 'stopped'" class="chip" @click="control('stop')">■ Стоп</button>
      </div>
      <div v-if="music.note" class="small muted center">{{ music.note }}</div>
      <div v-if="st?.error" class="small err center">{{ st.error }}</div>
    </div>
  </div>
</template>

<style scoped>
.player { position: fixed; inset: 0; z-index: 50; background: var(--bg); display: flex; flex-direction: column;
  padding: calc(8px + var(--safe-top)) 16px calc(12px + var(--safe-bottom)); }
header { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.ttl { flex: 1; text-align: center; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.body { flex: 1; min-height: 0; width: 100%; max-width: 560px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; padding-top: 8px; }
.art { flex: 1; min-height: 160px; display: flex; align-items: center; justify-content: center; color: var(--muted); }
.art img { max-width: 100%; max-height: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 18px; box-shadow: var(--shadow-lg); }
.lyrics, .queue { flex: 1; min-height: 160px; overflow-y: auto; }
.lyrics pre { white-space: pre-wrap; font: 600 19px/1.55 inherit; font-family: inherit; margin: 0; }
.q-tools { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 6px; }
.q-tools .small { margin-left: auto; }
.q { display: flex; align-items: center; }
.q.now .txt span { color: var(--accent); }
.q.past { opacity: 0.6; }
.hist { display: block; margin: 12px 0 4px; }
.q-main { flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px; justify-content: flex-start; text-align: left; border: 0;
  box-shadow: none; background: transparent; padding: 5px 2px; }
.q-main img, .ph { width: 40px; height: 40px; border-radius: 7px; object-fit: cover; flex: none; background: var(--surface-2); }
.txt { display: flex; flex-direction: column; min-width: 0; flex: 1; }
.txt span, .txt small { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.meta { display: flex; align-items: center; gap: 10px; }
.names { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.title { font-size: 21px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.seek input { width: 100%; accent-color: var(--accent); }
.times { display: flex; justify-content: space-between; }
.controls { display: flex; justify-content: space-between; align-items: center; }
.round { width: 54px; height: 54px; padding: 0; border-radius: 50%; font-size: 20px; }
.round.big { width: 72px; height: 72px; font-size: 28px; }
.icon-btn { width: 44px; height: 44px; padding: 0; border: 0; box-shadow: none; background: transparent; border-radius: 50%; font-size: 20px; flex: none; }
.icon-btn.on { color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, transparent); }
.heart { font-size: 26px; }
.heart.on { color: var(--danger); background: transparent; }
.extras, .outs { display: flex; gap: 6px; flex-wrap: wrap; justify-content: center; }
.outs .wide { flex-basis: 100%; text-align: center; }
.chip { min-height: 36px; padding: 0 14px; border-radius: 18px; font-size: 13.5px; }
.chip.on { border-color: var(--accent); color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, var(--surface)); }
.vol { display: flex; align-items: center; gap: 8px; }
.vol input { flex: 1; accent-color: var(--accent); }
.center { text-align: center; }
.err { color: var(--danger); }
</style>
