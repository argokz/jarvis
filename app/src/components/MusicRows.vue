<script setup lang="ts">
/**
 * Список треков, как в Яндекс Музыке: обложка, название, исполнитель, длина, ♥ и «⋯» — меню трека
 * (играть следующим, в конец очереди, волна по треку, нравится). Нажатие на трек — играть отсюда.
 */
import { computed, ref } from "vue";
import type { MusicRow } from "../lib/api";
import { like, mmss, music, playStation, queue } from "../lib/musicStore";
import Icon from "./Icon.vue";

const props = defineProps<{ rows: MusicRow[]; numbered?: boolean; limit?: number }>();
const emit = defineEmits<{ play: [index: number] }>();
const menu = ref<MusicRow | null>(null);
const shown = computed(() => (props.limit ? props.rows.slice(0, props.limit) : props.rows));
const playing = computed(() => music.st?.track?.ref ?? "");

const same = (a: string, b: string) => a.split(":")[0] === b.split(":")[0];

async function pick(what: "next" | "add" | "wave" | "like") {
  const t = menu.value;
  menu.value = null;
  if (!t) return;
  if (what === "wave") await playStation(`track:${t.id.split(":")[0]}`, `Волна по треку «${t.title}»`);
  else if (what === "like") await like(t, t);
  else await queue({ action: what, ref: t.id });
}
</script>

<template>
  <div class="rows">
    <div v-for="(t, i) in shown" :key="t.id + i" class="row" :class="{ now: playing && same(playing, t.id), off: !t.available }">
      <button class="main" :disabled="!t.available" @click="emit('play', i)">
        <span v-if="numbered" class="num muted">{{ i + 1 }}</span>
        <span class="pic">
          <img v-if="t.cover" :src="t.cover" alt="" loading="lazy" />
          <Icon v-else name="music" :size="16" />
          <span v-if="playing && same(playing, t.id)" class="eq" aria-hidden="true"><i></i><i></i><i></i></span>
        </span>
        <span class="txt">
          <span class="t">{{ t.title }}</span>
          <small class="muted">{{ t.artist }}</small>
        </span>
        <small class="muted dur">{{ t.duration ? mmss(t.duration) : "" }}</small>
      </button>
      <button class="icon-btn heart" :class="{ on: t.liked }" :aria-label="t.liked ? 'Убрать из «Мне нравится»' : 'Мне нравится'" @click="like(t, t)">
        {{ t.liked ? "♥" : "♡" }}
      </button>
      <button class="icon-btn" aria-label="Ещё" @click="menu = t"><Icon name="dots" :size="18" /></button>
    </div>
  </div>
  <Teleport to="body">
    <div v-if="menu" class="sheet-bg" role="dialog" aria-modal="true" aria-label="Меню трека" @click.self="menu = null">
      <div class="sheet" role="menu">
        <div class="sheet-head">
          <img v-if="menu.cover" :src="menu.cover" alt="" />
          <span class="txt"><b>{{ menu.title }}</b><small class="muted">{{ menu.artist }}</small></span>
        </div>
        <button role="menuitem" @click="pick('next')">⤵ Играть следующим</button>
        <button role="menuitem" @click="pick('add')">☰ В конец очереди</button>
        <button role="menuitem" @click="pick('wave')">〰 Моя волна по треку</button>
        <button role="menuitem" @click="pick('like')">{{ menu.liked ? "♥ Убрать из «Мне нравится»" : "♡ Мне нравится" }}</button>
        <button class="ghost" aria-label="Закрыть меню" @click="menu = null">Закрыть</button>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.rows { display: flex; flex-direction: column; }
.row { display: flex; align-items: center; gap: 2px; border-radius: 10px; }
.row.now .t { color: var(--accent); }
.row.off { opacity: 0.45; }
.main { flex: 1; min-width: 0; display: flex; align-items: center; gap: 12px; justify-content: flex-start; text-align: left;
  border: 0; box-shadow: none; background: transparent; padding: 6px 4px; border-radius: 10px; }
.num { width: 22px; text-align: right; font-size: 13px; flex: none; }
.pic { position: relative; width: 46px; height: 46px; border-radius: 8px; overflow: hidden; flex: none; background: var(--surface-2);
  display: flex; align-items: center; justify-content: center; color: var(--muted); }
.pic img { width: 100%; height: 100%; object-fit: cover; }
.eq { position: absolute; inset: 0; background: rgb(0 0 0 / 0.45); display: flex; align-items: flex-end; justify-content: center; gap: 3px; padding-bottom: 12px; }
.eq i { width: 3px; height: 14px; background: #fff; border-radius: 2px; animation: eq 0.9s ease-in-out infinite; }
.eq i:nth-child(2) { animation-delay: -0.3s; }
.eq i:nth-child(3) { animation-delay: -0.6s; }
@keyframes eq { 0%, 100% { transform: scaleY(0.35); } 50% { transform: scaleY(1); } }
.txt { display: flex; flex-direction: column; min-width: 0; flex: 1; }
.txt .t, .txt small { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.t { font-weight: 500; }
.dur { flex: none; font-size: 12.5px; }
.icon-btn { width: 40px; height: 40px; padding: 0; border: 0; box-shadow: none; background: transparent; border-radius: 50%; flex: none; font-size: 18px; color: var(--muted); }
.heart.on { color: var(--danger); }
.sheet-bg { position: fixed; inset: 0; background: rgb(0 0 0 / 0.5); z-index: 60; display: flex; align-items: flex-end; justify-content: center; }
.sheet { width: min(520px, 100%); background: var(--surface); border-radius: 18px 18px 0 0; padding: 14px 14px calc(14px + var(--safe-bottom));
  display: flex; flex-direction: column; gap: 6px; }
.sheet button { justify-content: flex-start; min-height: 48px; font-size: 15.5px; }
.sheet button.ghost { justify-content: center; }
.sheet-head { display: flex; align-items: center; gap: 12px; padding: 4px 4px 10px; border-bottom: 1px solid var(--line); margin-bottom: 4px; }
.sheet-head img { width: 52px; height: 52px; border-radius: 8px; object-fit: cover; }
</style>
