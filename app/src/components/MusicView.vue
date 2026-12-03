<script setup lang="ts">
/**
 * Музыка, устроенная как приложение Яндекс Музыки: «Главная» (Моя волна с настройками, волны по настроению
 * и занятию, плейлисты дня, новинки, чарт), «Коллекция» («Мне нравится», плейлисты, альбомы, исполнители),
 * «Поиск» по мере набора. Любой плейлист, альбом или исполнитель открывается списком треков; внизу —
 * мини-плеер, по нажатию — большой плеер с очередью и текстом. Играет компьютер или телевизор, здесь — пульт.
 */
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import type { MusicCard, MusicRow, MusicSearch } from "../lib/api";
import { api } from "../lib/state";
import { act, big, control, like, loadState, music, openList, play, playFromList, playQuery, playStation, queue } from "../lib/musicStore";
import Icon from "./Icon.vue";
import MusicPlayer from "./MusicPlayer.vue";
import MusicRows from "./MusicRows.vue";

type Tab = "home" | "collection" | "search";
const tab = ref<Tab>("home");
const query = ref("");
const found = ref<MusicSearch | null>(null);
const searching = ref(false);
const showWave = ref(false);
const wave = ref({ diversity: "default", mood: "all", language: "any" });
let timer: ReturnType<typeof setInterval> | undefined;
let tick: ReturnType<typeof setInterval> | undefined;
let typing: ReturnType<typeof setTimeout> | undefined;

const DIVERSITY = [["default", "По умолчанию"], ["favorite", "Любимое"], ["discover", "Незнакомое"], ["popular", "Популярное"]];
const MOOD = [["all", "Любое"], ["active", "Бодрое"], ["fun", "Весёлое"], ["calm", "Спокойное"], ["sad", "Грустное"]];
const LANGUAGE = [["any", "Любой"], ["russian", "Русский"], ["not-russian", "Иностранный"], ["without-words", "Без слов"]];

const st = computed(() => music.st);
const t = computed(() => st.value?.track ?? null);
const progress = computed(() => (t.value?.duration ? Math.min(100, ((st.value?.position ?? 0) / t.value.duration) * 100) : 0));
const waveOn = computed(() => st.value?.state !== "stopped" && st.value?.now === "Моя волна");
const list = computed(() => music.list);

const asRows = (items: MusicSearch["tracks"]): MusicRow[] =>
  items.map((x) => ({ id: x.id, title: x.title, artist: x.artist ?? "", cover: x.cover, duration: x.duration ?? 0, liked: false, available: true }));
const foundRows = computed(() => (found.value ? asRows(found.value.tracks) : []));

async function loadHome(fresh = false) {
  if (!st.value?.yandex) return;
  const [h, c] = await Promise.all([api.musicHome(fresh).catch(() => null), api.musicCollection(fresh).catch(() => null)]);
  if (h) music.home = h;
  if (c) music.coll = c;
}

watch(query, (q) => {
  clearTimeout(typing);
  if (!q.trim()) return (found.value = null);
  typing = setTimeout(search, 450); // ищем по мере набора, как в приложении Яндекса
});

async function search() {
  const q = query.value.trim();
  if (!q) return;
  searching.value = true;
  try {
    const r = await api.musicSearch(q);
    if (q === query.value.trim()) found.value = r;
  } catch {
    /* сеть — пусть набирает дальше */
  } finally {
    searching.value = false;
  }
}

async function applyWave() {
  await act("wave", () => api.musicWave(wave.value));
  showWave.value = false;
}

function openCard(kind: string, c: MusicCard) {
  void openList(kind, String(kind === "playlist" ? c.kind : c.id), c.uid ?? "");
}

async function shuffleList() {
  const l = list.value;
  if (!l?.tracks.length) return;
  const i = Math.floor(Math.random() * l.tracks.length);
  await play(l.kind, l.id, l.title, l.uid, i);
  await queue({ action: "shuffle" });
}

onMounted(async () => {
  await loadState();
  if (st.value) wave.value = { ...st.value.wave };
  timer = setInterval(loadState, 3000); // играет компьютер — сверяемся с ним раз в 3 с
  tick = setInterval(() => {
    if (st.value?.state === "playing") st.value.position += 1; // между сверками время идёт само
  }, 1000);
  await loadHome();
});
onUnmounted(() => {
  clearInterval(timer);
  clearInterval(tick);
  clearTimeout(typing);
});
</script>

<template>
  <div class="music">
    <div class="page scroll content">
      <!-- открытый список: плейлист, альбом, исполнитель, «Мне нравится», чарт -->
      <template v-if="list">
        <button class="back ghost" @click="music.list = null">‹ Назад</button>
        <div class="list-head">
          <div class="list-art" :class="{ round: list.kind === 'artist', likes: list.kind === 'likes' }">
            <img v-if="list.cover" :src="list.cover" alt="" />
            <span v-else>{{ list.kind === "likes" ? "♥" : "♪" }}</span>
          </div>
          <div class="list-info">
            <small class="muted">{{ { playlist: "Плейлист", album: "Альбом", artist: "Исполнитель", likes: "Коллекция", chart: "Чарт" }[list.kind] }}</small>
            <h2>{{ list.title || "Загружаю…" }}</h2>
            <small v-if="list.subtitle" class="muted sub2">{{ list.subtitle }}</small>
            <small v-if="list.tracks.length" class="muted">{{ list.tracks.length }} треков</small>
            <div class="list-btns">
              <button class="primary" :disabled="!list.tracks.length" @click="playFromList(0)">▶ Слушать</button>
              <button :disabled="!list.tracks.length" @click="shuffleList">🔀 Вперемешку</button>
              <button v-if="list.kind === 'artist'" @click="playStation(`artist:${list.id}`, `Волна по исполнителю ${list.title}`)">〰 Волна</button>
            </div>
          </div>
        </div>
        <p v-if="music.listLoading" class="muted">Загружаю треки…</p>
        <MusicRows :rows="list.tracks" :numbered="list.kind === 'album' || list.kind === 'chart'" @play="playFromList" />
      </template>

      <template v-else>
        <div class="tabs" role="tablist">
          <button v-for="[id, label] in ([['home', 'Главная'], ['collection', 'Коллекция'], ['search', 'Поиск']] as const)" :key="id"
                  role="tab" :aria-selected="tab === id" :class="{ on: tab === id }" @click="tab = id">{{ label }}</button>
        </div>

        <div v-if="!st?.yandex" class="card small muted">Каталог и «Моя волна» появятся, когда в настройках ядра будет токен Яндекс Музыки.</div>

        <!-- ГЛАВНАЯ -->
        <template v-else-if="tab === 'home'">
          <section class="wave-hero" :class="{ live: waveOn }">
            <button class="wave-play" :disabled="music.busy === 'Моя волна'" @click="waveOn ? control('toggle') : playQuery('моя волна', 'Моя волна')">
              <span class="wp-icon">{{ waveOn && st?.state === "playing" ? "⏸" : "▶" }}</span> Моя волна
            </button>
            <button class="wave-set-btn" :class="{ on: showWave }" @click="showWave = !showWave">⚙ Настроить</button>
            <div v-if="showWave" class="wave-set">
              <div v-for="[label, opts, key] in ([['Характер', DIVERSITY, 'diversity'], ['Настроение', MOOD, 'mood'], ['Язык', LANGUAGE, 'language']] as const)" :key="key" class="row">
                <span class="small lbl">{{ label }}</span>
                <div class="chips">
                  <button v-for="[v, name] in opts" :key="v" type="button" class="chip" :class="{ on: (wave as Record<string, string>)[key] === v }" @click="(wave as Record<string, string>)[key] = v">{{ name }}</button>
                </div>
              </div>
              <button class="primary small" :disabled="music.busy === 'wave'" @click="applyWave">Применить</button>
            </div>
          </section>

          <section v-for="g in music.home?.stations ?? []" :key="g.title">
            <h3>{{ g.title }}</h3>
            <div class="hscroll">
              <button v-for="s in g.items" :key="s.id" class="station" :style="{ '--st': s.color || 'var(--accent)' }"
                      :class="{ playing: st?.now === s.title && st?.state !== 'stopped' }" @click="playStation(s.id, s.title)">
                <img v-if="s.icon" :src="s.icon" alt="" loading="lazy" />
                <span>{{ s.title }}</span>
              </button>
            </div>
          </section>

          <section v-if="music.home?.daily.length">
            <h3>Собрано для вас</h3>
            <div class="hscroll">
              <button v-for="p in music.home.daily" :key="p.kind" class="card-tile" @click="openCard('playlist', p)">
                <img v-if="p.cover" :src="big(p.cover)" alt="" loading="lazy" /><span v-else class="ph"><Icon name="music" :size="22" /></span>
                <span class="tt">{{ p.title }}</span><small class="muted two">{{ p.about || `${p.count} треков` }}</small>
              </button>
            </div>
          </section>

          <section v-if="music.home?.releases.length">
            <h3>Новые релизы</h3>
            <div class="hscroll">
              <button v-for="a in music.home.releases" :key="a.id" class="card-tile" @click="openCard('album', a)">
                <img v-if="a.cover" :src="big(a.cover)" alt="" loading="lazy" /><span v-else class="ph"><Icon name="music" :size="22" /></span>
                <span class="tt">{{ a.title }}</span><small class="muted">{{ a.artist }}</small>
              </button>
            </div>
          </section>

          <section v-if="music.home?.chart.tracks.length">
            <div class="sec-head"><h3>{{ music.home.chart.title }}</h3><button class="ghost small" @click="openList('chart')">Весь чарт ›</button></div>
            <MusicRows :rows="music.home.chart.tracks" numbered :limit="10" @play="(i) => play('chart', '', 'Чарт', '', i)" />
          </section>
          <p v-if="!music.home" class="muted">Загружаю главную…</p>
          <button class="ghost small refresh" @click="loadHome(true)"><Icon name="refresh" :size="14" /> Обновить</button>
        </template>

        <!-- КОЛЛЕКЦИЯ -->
        <template v-else-if="tab === 'collection'">
          <button class="likes-card" @click="openList('likes')">
            <span class="heart-big">♥</span>
            <span class="txt"><b>Мне нравится</b><small class="muted">{{ music.coll?.likes ?? "…" }} треков</small></span>
            <span class="play-likes" role="button" aria-label="Слушать «Мне нравится»" @click.stop="playQuery('мне нравится', 'Мне нравится')">▶</span>
          </button>

          <section v-if="music.coll?.own.length">
            <h3>Мои плейлисты</h3>
            <div class="grid">
              <button v-for="p in music.coll.own" :key="p.kind" class="card-tile" @click="openCard('playlist', p)">
                <img v-if="p.cover" :src="big(p.cover)" alt="" loading="lazy" /><span v-else class="ph"><Icon name="music" :size="22" /></span>
                <span class="tt">{{ p.title }}</span><small class="muted">{{ p.count }} треков</small>
              </button>
            </div>
          </section>
          <section v-if="music.coll?.albums.length">
            <h3>Альбомы</h3>
            <div class="hscroll">
              <button v-for="a in music.coll.albums" :key="a.id" class="card-tile" @click="openCard('album', a)">
                <img v-if="a.cover" :src="big(a.cover)" alt="" loading="lazy" /><span v-else class="ph"><Icon name="music" :size="22" /></span>
                <span class="tt">{{ a.title }}</span><small class="muted">{{ a.artist }}</small>
              </button>
            </div>
          </section>
          <section v-if="music.coll?.artists.length">
            <h3>Исполнители</h3>
            <div class="grid artists">
              <button v-for="a in music.coll.artists" :key="a.id" class="artist" @click="openCard('artist', a)">
                <img v-if="a.cover" :src="a.cover" alt="" loading="lazy" /><span v-else class="ph round-ph"><Icon name="music" :size="20" /></span>
                <span class="tt">{{ a.title }}</span>
              </button>
            </div>
          </section>
          <p v-if="!music.coll" class="muted">Загружаю коллекцию…</p>
        </template>

        <!-- ПОИСК -->
        <template v-else>
          <form class="search" @submit.prevent="search">
            <Icon name="search" :size="18" />
            <input v-model="query" placeholder="Трек, альбом, исполнитель, плейлист" aria-label="Поиск музыки" enterkeyhint="search" />
            <button v-if="query" type="button" class="icon-x" aria-label="Очистить" @click="query = ''">✕</button>
          </form>
          <p v-if="searching && !found" class="muted">Ищу…</p>
          <template v-if="found">
            <section v-if="foundRows.length">
              <h3>Треки</h3>
              <MusicRows :rows="foundRows" @play="(i) => play('track', foundRows[i].id, `${foundRows[i].artist} — ${foundRows[i].title}`)" />
            </section>
            <section v-if="found.artists.length">
              <h3>Исполнители</h3>
              <div class="hscroll">
                <button v-for="a in found.artists" :key="a.id" class="artist" @click="openList('artist', a.id)">
                  <img v-if="a.cover" :src="a.cover" alt="" loading="lazy" /><span v-else class="ph round-ph"><Icon name="music" :size="20" /></span>
                  <span class="tt">{{ a.title }}</span>
                </button>
              </div>
            </section>
            <section v-if="found.albums.length">
              <h3>Альбомы</h3>
              <div class="hscroll">
                <button v-for="a in found.albums" :key="a.id" class="card-tile" @click="openList('album', a.id)">
                  <img v-if="a.cover" :src="big(a.cover)" alt="" loading="lazy" /><span v-else class="ph"><Icon name="music" :size="22" /></span>
                  <span class="tt">{{ a.title }}</span><small class="muted">{{ [a.artist, a.year].filter(Boolean).join(" · ") }}</small>
                </button>
              </div>
            </section>
            <section v-if="found.playlists.length">
              <h3>Плейлисты</h3>
              <div class="hscroll">
                <button v-for="p in found.playlists" :key="p.id + p.uid" class="card-tile" @click="openList('playlist', p.id, p.uid)">
                  <img v-if="p.cover" :src="big(p.cover)" alt="" loading="lazy" /><span v-else class="ph"><Icon name="music" :size="22" /></span>
                  <span class="tt">{{ p.title }}</span><small class="muted">{{ p.count }} треков</small>
                </button>
              </div>
            </section>
            <p v-if="!foundRows.length && !found.artists.length && !found.albums.length && !found.playlists.length" class="muted">Ничего не нашлось.</p>
          </template>
        </template>
      </template>
    </div>

    <!-- мини-плеер -->
    <div v-if="t" class="mini" role="button" tabindex="0" aria-label="Открыть плеер" @click="music.player = true" @keydown.enter="music.player = true">
      <div class="mini-bar"><span :style="{ width: `${progress}%` }"></span></div>
      <img v-if="t.cover" :src="t.cover" alt="" />
      <span class="txt"><b>{{ t.title }}</b><small class="muted">{{ t.artist }}{{ (st?.outputs?.length ?? 1) > 1 || (st?.outputs?.[0] ?? "pc") !== "pc" ? ` · ${(st?.outputs ?? []).length} ${(st?.outputs ?? []).length === 1 ? "место" : "места"}` : "" }}</small></span>
      <button class="icon-btn heart" :class="{ on: t.liked }" :aria-label="t.liked ? 'Убрать из «Мне нравится»' : 'Мне нравится'" @click.stop="like(t)">{{ t.liked ? "♥" : "♡" }}</button>
      <button class="icon-btn" :aria-label="st?.state === 'playing' ? 'Пауза' : 'Играть'" @click.stop="control('toggle')">{{ st?.state === "playing" ? "⏸" : "▶" }}</button>
      <button class="icon-btn" aria-label="Следующий" @click.stop="control('next')">⏭</button>
    </div>
    <div v-if="music.note && !music.player" class="toast">{{ music.note }}</div>

    <MusicPlayer v-if="music.player" />
  </div>
</template>

<style scoped>
.music { flex: 1; min-height: 0; display: flex; flex-direction: column; position: relative; }
.content { padding: 12px 16px 20px; display: flex; flex-direction: column; gap: 18px; flex: 1; min-height: 0; }
h2 { margin: 2px 0; font-size: 24px; }
h3 { margin: 0 0 8px; font-size: 18px; }
.card { padding: 14px 16px; border-radius: var(--radius); background: var(--surface); border: 1px solid var(--line); }
.tabs { display: flex; gap: 6px; position: sticky; top: -12px; z-index: 2; background: var(--bg); padding: 6px 0; }
.tabs button { border-radius: 20px; min-height: 38px; padding: 0 18px; box-shadow: none; }
.tabs button.on { background: var(--text); color: var(--bg); border-color: var(--text); }

.wave-hero { border-radius: 22px; padding: 26px 20px; display: flex; flex-direction: column; align-items: center; gap: 12px;
  background: radial-gradient(120% 90% at 30% 20%, #e6c74a 0%, #c0583a 38%, #5a1f5e 70%, #14121a 100%); color: #fff; }
.wave-hero.live { animation: breathe 6s ease-in-out infinite; }
@keyframes breathe { 50% { filter: saturate(1.35) brightness(1.08); } }
.wave-play { background: transparent; border: 0; box-shadow: none; color: #fff; font-size: 34px; font-weight: 800; letter-spacing: -0.02em; gap: 12px; }
.wave-play:hover:not(:disabled) { background: rgb(255 255 255 / 0.08); }
.wp-icon { font-size: 26px; }
.wave-set-btn { background: rgb(255 255 255 / 0.18); border: 0; color: #fff; border-radius: 20px; box-shadow: none; }
.wave-set-btn.on, .wave-set-btn:hover:not(:disabled) { background: rgb(255 255 255 / 0.3); }
.wave-set { width: 100%; display: flex; flex-direction: column; gap: 10px; background: rgb(0 0 0 / 0.35); border-radius: 16px; padding: 12px; }
.row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.lbl { min-width: 90px; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { min-height: 36px; padding: 0 14px; border-radius: 18px; font-size: 13.5px; }
.chip.on { border-color: var(--accent); color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, var(--surface)); }
.wave-set .chip { background: rgb(255 255 255 / 0.1); color: #fff; border-color: transparent; }
.wave-set .chip.on { background: #fff; color: #111; }

.hscroll { display: flex; gap: 12px; overflow-x: auto; padding-bottom: 6px; scroll-snap-type: x proximity; }
.hscroll > * { scroll-snap-align: start; flex: none; }
.station { width: 108px; flex-direction: column; gap: 6px; padding: 12px 6px; border-radius: 16px; border: 0;
  background: color-mix(in srgb, var(--st) 26%, var(--surface)); font-size: 13px; text-align: center; }
.station img { width: 52px; height: 52px; border-radius: 50%; background: var(--st); }
.station.playing { outline: 2px solid var(--st); }
.card-tile { width: 150px; flex-direction: column; align-items: stretch; gap: 3px; padding: 0; text-align: left; border: 0; box-shadow: none; background: transparent; }
.card-tile img, .ph { width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 12px; background: var(--surface-2); display: flex; align-items: center; justify-content: center; color: var(--muted); }
.tt { font-weight: 600; font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-top: 4px; }
.card-tile small { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.card-tile small.two { white-space: normal; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 14px; }
.grid .card-tile { width: auto; }
.grid.artists { grid-template-columns: repeat(auto-fill, minmax(104px, 1fr)); }
.artist { width: 104px; flex-direction: column; gap: 6px; padding: 0; border: 0; box-shadow: none; background: transparent; }
.grid .artist { width: auto; }
.artist img, .round-ph { width: 100%; aspect-ratio: 1; border-radius: 50%; object-fit: cover; }
.artist .tt { text-align: center; font-weight: 500; font-size: 13px; max-width: 100%; }
.sec-head { display: flex; align-items: center; justify-content: space-between; }
.refresh { align-self: center; }

.likes-card { display: flex; align-items: center; gap: 14px; justify-content: flex-start; padding: 14px 16px; border-radius: 18px; text-align: left;
  background: linear-gradient(120deg, color-mix(in srgb, var(--danger) 30%, var(--surface)), var(--surface)); }
.heart-big { width: 60px; height: 60px; border-radius: 14px; background: var(--danger); color: #fff; font-size: 30px; display: flex; align-items: center; justify-content: center; }
.likes-card .txt { flex: 1; display: flex; flex-direction: column; }
.likes-card b { font-size: 19px; }
.play-likes { width: 46px; height: 46px; border-radius: 50%; background: var(--accent); color: var(--accent-text); display: flex; align-items: center; justify-content: center; font-size: 18px; }

.search { display: flex; align-items: center; gap: 8px; padding: 0 12px; border-radius: 14px; background: var(--surface); border: 1px solid var(--line); color: var(--muted); }
.search input { flex: 1; border: 0; background: transparent; min-height: 48px; outline: none; color: var(--text); font-size: 16px; }
.icon-x { border: 0; box-shadow: none; background: transparent; padding: 6px; }

.back { align-self: flex-start; box-shadow: none; border: 0; padding-left: 0; font-size: 16px; }
.list-head { display: flex; gap: 18px; align-items: flex-end; flex-wrap: wrap; }
.list-art { width: 168px; height: 168px; border-radius: 16px; overflow: hidden; background: var(--surface-2); flex: none; display: flex; align-items: center;
  justify-content: center; font-size: 56px; color: var(--muted); box-shadow: var(--shadow-md); }
.list-art.round { border-radius: 50%; }
.list-art.likes { background: var(--danger); color: #fff; }
.list-art img { width: 100%; height: 100%; object-fit: cover; }
.list-info { flex: 1; min-width: 220px; display: flex; flex-direction: column; gap: 2px; }
.sub2 { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.list-btns { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
.list-btns button { border-radius: 22px; min-height: 42px; }

.mini { position: relative; display: flex; align-items: center; gap: 10px; padding: 8px 10px 8px 12px; margin: 0 10px 8px; border-radius: 16px;
  background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow-md); cursor: pointer; overflow: hidden; flex: none;
  width: calc(100% - 20px); max-width: 840px; align-self: center; }
.mini-bar { position: absolute; left: 0; right: 0; top: 0; height: 2px; }
.mini-bar span { display: block; height: 100%; background: var(--accent); }
.mini img { width: 44px; height: 44px; border-radius: 8px; object-fit: cover; flex: none; }
.mini .txt { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.mini .txt b, .mini .txt small { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.icon-btn { width: 42px; height: 42px; padding: 0; border: 0; box-shadow: none; background: transparent; border-radius: 50%; font-size: 19px; flex: none; }
.heart.on { color: var(--danger); }
.toast { position: absolute; left: 50%; bottom: 76px; transform: translateX(-50%); background: var(--text); color: var(--bg); padding: 8px 14px;
  border-radius: 12px; font-size: 13.5px; max-width: 90%; z-index: 3; box-shadow: var(--shadow-md); }
@media (max-width: 520px) {
  .list-art { width: 128px; height: 128px; }
  .card-tile { width: 132px; }
  .wave-play { font-size: 28px; }
}
</style>
