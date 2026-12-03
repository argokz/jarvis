<script setup lang="ts">
/**
 * Камеры: смотреть вебкамеру ПК и камеры телефона/планшета с любого своего устройства.
 * Камера включается, только пока её смотрят, и только там, где это разрешено; на устройстве-камере в это
 * время видна плашка «камеру смотрят». Внизу — разрешение для камеры этого устройства.
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch as vwatch } from "vue";
import type { CameraSource, IpCamera } from "../lib/api";
import { cameraFacing, deviceId, saveCameraFacing, type Facing } from "../lib/cameras";
import { desktop } from "../lib/desktop";
import { api, callDevice, cameraStreamUrl, refreshCameras, setCameraAllow, setPcCamera, state, syncCamera } from "../lib/state";
import Icon from "./Icon.vue";
import IpCameraForm from "./IpCameraForm.vue";
import CameraControl from "./CameraControl.vue";
import RecordingsPanel from "./RecordingsPanel.vue";
import PtzPad from "./PtzPad.vue";
import PeoplePanel from "./PeoplePanel.vue";

const open = ref<CameraSource | null>(null);
const src = ref("");
const failed = ref("");
const loading = ref(false);
const facing = ref<Facing>(cameraFacing());
// на ПК вебкамеру отдаёт само ядро; камера «этого устройства» — для телефона, планшета и браузера
const onPc = computed(() => desktop.present && !desktop.mobile);
const sources = computed(() => state.cameras?.sources ?? []);

let noFrames: ReturnType<typeof setTimeout> | undefined;
let firstFrame: ReturnType<typeof setInterval> | undefined;
const NO_FRAMES_MS = 15000;
const streamImg = ref<HTMLImageElement | null>(null);

async function watch(cam: CameraSource) {
  open.value = cam;
  failed.value = "";
  src.value = "";
  loading.value = true;
  clearTimeout(noFrames);
  // нет ни одного кадра за 15 с — камера выключена или не в сети: говорим об этом, а не держим чёрный экран
  clearInterval(firstFrame);
  // первый кадр пришёл — у картинки появился размер (событие load у MJPEG бывает не во всех WebView)
  firstFrame = setInterval(() => {
    if ((streamImg.value?.naturalWidth ?? 0) > 0) {
      loading.value = false;
      clearInterval(firstFrame);
    }
  }, 500);
  noFrames = setTimeout(() => {
    if (loading.value && open.value?.id === cam.id) {
      failed.value = "Камера не присылает кадры: она выключена или пропала из сети. Проверьте питание и Wi-Fi камеры.";
      loading.value = false;
    }
  }, NO_FRAMES_MS);
  try {
    src.value = await cameraStreamUrl(cam.id);
  } catch (e) {
    failed.value = e instanceof Error ? e.message : String(e);
    loading.value = false;
  }
}

function close() {
  clearTimeout(noFrames);
  clearInterval(firstFrame);
  src.value = ""; // снятый src обрывает поток — камера там гаснет, если больше никто не смотрит
  sound.value = false;
  audioSrc.value = "";
  open.value = null;
  note.value = "";
}

// --- звук, снимок, микрофон камеры в окне просмотра ------------------------------------------------------
const sound = ref(false);
const audioSrc = ref("");
const note = ref("");
const mic = ref<boolean | null>(null);
const isIp = computed(() => !!open.value && open.value.kind === "ip");
const controllable = computed(() => !!open.value && (state.cameras?.ip ?? []).some((c) => c.id === open.value?.id));

async function setSound(on: boolean) {
  sound.value = on;
  audioSrc.value = "";
  if (!on || !open.value) return;
  try {
    audioSrc.value = (await cameraStreamUrl(open.value.id)).replace("/cameras/stream?", "/cameras/audio?");
  } catch (e) {
    note.value = e instanceof Error ? e.message : String(e);
    sound.value = false;
  }
}

async function snap() {
  if (!open.value) return;
  note.value = "Снимаю…";
  try {
    note.value = (await api.cameraDo("snapshot", open.value.name)).text;
  } catch (e) {
    note.value = e instanceof Error ? e.message : String(e);
  }
}

async function loadMic() {
  mic.value = null;
  if (!controllable.value || !open.value) return;
  try {
    mic.value = (await api.cameraControl(open.value.id)).audio;
  } catch {
    mic.value = null;
  }
}

async function toggleMic() {
  if (!open.value || mic.value === null) return;
  try {
    note.value = (await api.cameraDo(mic.value ? "mic_off" : "mic_on", open.value.name)).text;
    mic.value = !mic.value;
  } catch (e) {
    note.value = e instanceof Error ? e.message : String(e);
  }
}

// --- запись камер ПК и устройств (хранится сутки) -------------------------------------------------------
const myCam = `dev-${deviceId()}`;
const recording = (id: string) => state.cameras?.record.includes(id) ?? false;
async function setRecord(id: string, on: boolean) {
  try {
    state.cameras = await api.cameraRecord(id, on);
  } catch (e) {
    state.cameraNote = e instanceof Error ? e.message : String(e);
  }
}
const hasRecordings = computed(() => !!(state.cameras?.ip.length || state.cameras?.record.length));

// --- «покажи камеру / записи» голосом или в чате ------------------------------------------------------
const recPanel = ref<HTMLElement | null>(null);
async function onShow() {
  const cmd = state.show;
  if (!cmd) return;
  if (cmd.what === "hide") return close();
  if (cmd.what === "recordings") {
    close();
    await refreshCameras();
    await nextTick();
    recPanel.value?.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  if (!state.cameras) await refreshCameras();
  const cam = sources.value.find((c) => c.id === cmd.camera);
  if (!cam) return;
  if (open.value?.id !== cam.id) await watch(cam);
  if (cmd.sound !== null) await setSound(cmd.sound);
  if (cmd.what === "snapshot" && cmd.file) note.value = "Снимок сохранён — он в «Записях» → «Снимки».";
}
vwatch(() => state.show?.at, () => void onShow());
vwatch(() => open.value?.id, () => void loadMic());

function setFacing(f: Facing) {
  facing.value = f;
  saveCameraFacing(f);
  if (state.cameraAllow) {
    setCameraAllow(false); // переоткрыть камеру с другой стороны
    setCameraAllow(true);
  }
}

// форма IP-камеры: null — закрыта, "new" — новая, иначе — правка этой камеры
const editing = ref<IpCamera | "new" | null>(null);
const tuning = ref(""); // у какой IP-камеры открыты настройки (ночная подсветка, переворот…)
async function removeIp(cam: IpCamera) {
  if (!confirm(`Удалить камеру «${cam.name}»? Пароль от неё тоже будет удалён из ядра.`)) return;
  try {
    state.cameras = await api.cameraIpRemove(cam.id);
  } catch (e) {
    state.cameraNote = e instanceof Error ? e.message : String(e);
  }
}

const onKey = (e: KeyboardEvent) => e.key === "Escape" && open.value && close();
onMounted(() => {
  void refreshCameras().then(() => {
    if (state.show && Date.now() - state.show.at < 10000) void onShow(); // пришли сюда по команде «покажи»
  });
  syncCamera();
  window.addEventListener("keydown", onKey);
});
onUnmounted(() => {
  window.removeEventListener("keydown", onKey);
  close();
});
</script>

<template>
  <div class="page scroll cams">
    <div class="head">
      <h3>Камеры</h3>
      <button class="small" @click="refreshCameras()"><Icon name="refresh" :size="15" /> Обновить</button>
    </div>

    <div v-if="sources.length" class="grid">
      <button v-for="cam in sources" :key="cam.id" type="button" class="cam" @click="watch(cam)">
        <span class="cam-ico" :class="cam.kind"><Icon name="camera" :size="22" /></span>
        <span class="cam-text">
          <b>{{ cam.name }}</b>
          <small v-if="recording(cam.id)" class="rec-badge">● запись</small>
          <small>{{ cam.watching.length ? `смотрят: ${cam.watching.join(", ")}` : cam.kind === "pc" ? "вебкамера ПК" : cam.kind === "ip" ? "IP-камера" : "камера устройства" }}</small>
        </span>
        <span class="go"><Icon name="play" :size="16" /></span>
      </button>
    </div>
    <div v-else class="empty card">
      <b>Камер пока нет</b>
      <p class="small muted">
        Добавьте IP-камеру ниже. Камера телефона или планшета появляется, когда на нём разрешено её смотреть
        («Камера этого устройства»); вебкамера ПК — в этом же разделе в приложении на компьютере.
      </p>
    </div>

    <div class="card form">
      <b>IP-камеры</b>
      <p class="small muted">Камеры в сети дома (RTSP): ядро берёт с них видео, только пока его смотрят, — с любого вашего устройства, и дома, и вне его.</p>
      <div v-for="cam in state.cameras?.ip ?? []" :key="cam.id" class="ip-row">
        <span class="cam-ico ip"><Icon name="camera" :size="18" /></span>
        <span class="cam-text">
          <b>{{ cam.name }}</b>
          <small>{{ cam.host }}:{{ cam.port }}{{ cam.path }}{{ cam.user ? ` · ${cam.user}` : "" }}{{ cam.password_set ? " · пароль задан" : "" }}</small>
        </span>
        <button type="button" class="small" :class="{ on: tuning === cam.id }" @click="tuning = tuning === cam.id ? '' : cam.id">Управление</button>
        <button type="button" class="small" @click="editing = cam">Изменить</button>
        <button type="button" class="small danger" @click="removeIp(cam)">Удалить</button>
        <CameraControl v-if="tuning === cam.id" :id="cam.id" :name="cam.name" class="ctl-wide" />
      </div>
      <IpCameraForm
        v-if="editing" :key="editing === 'new' ? 'new' : editing.id" :camera="editing === 'new' ? null : editing"
        @done="editing = null" @cancel="editing = null"
      />
      <button v-else type="button" class="add" @click="editing = 'new'"><Icon name="plus" :size="16" /> Добавить IP-камеру</button>
    </div>

    <div ref="recPanel"><RecordingsPanel v-if="hasRecordings" /></div>

    <div class="card form">
      <b>Разговор</b>
      <p class="small muted">Позвоните на своё устройство с открытым приложением: удерживайте кнопку и говорите, отпустите — слышите, что отвечают. Звук идёт через ядро и не записывается.</p>
      <div v-for="p in state.intercomPeers" :key="p.id" class="ip-row">
        <span class="cam-text"><b>{{ p.name }}</b><small>{{ p.busy ? "занят разговором" : "в сети" }}</small></span>
        <button type="button" class="small" :disabled="p.busy || !!state.call" @click="callDevice(p.id)">🗣 Позвонить</button>
      </div>
      <p v-if="!state.intercomPeers.length" class="small muted">Других устройств с открытым приложением нет.</p>
    </div>

    <PeoplePanel />

    <div v-if="onPc" class="card form">
      <b>Вебкамера этого компьютера</b>
      <p class="small muted">Включается, только пока её смотрят с вашего устройства; горит индикатор камеры.</p>
      <label v-if="state.cameras?.pc.present" class="switch-row">
        <input type="checkbox" :checked="state.cameras?.pc.allowed" @change="setPcCamera(($event.target as HTMLInputElement).checked)" />
        <span>Разрешить смотреть вебкамеру ПК</span>
      </label>
      <label v-if="state.cameras?.pc.allowed" class="switch-row">
        <input type="checkbox" :checked="recording('pc')" @change="setRecord('pc', ($event.target as HTMLInputElement).checked)" />
        <span>Записывать вебкамеру ПК круглосуточно (хранится сутки)</span>
      </label>
      <p v-else class="small muted">Вебкамера не найдена.</p>
    </div>

    <div v-else class="card form">
      <b>Камера этого устройства</b>
      <p class="small muted">
        Разрешите — и камеру можно будет смотреть с других ваших устройств, пока приложение здесь открыто.
        Камера включается, только пока её смотрят, и сверху появляется плашка с кнопкой «Остановить».
      </p>
      <label class="switch-row">
        <input type="checkbox" :checked="state.cameraAllow" @change="setCameraAllow(($event.target as HTMLInputElement).checked)" />
        <span>Разрешить смотреть камеру этого устройства</span>
      </label>
      <label v-if="state.cameraAllow" class="switch-row">
        <input type="checkbox" :checked="recording(myCam)" @change="setRecord(myCam, ($event.target as HTMLInputElement).checked)" />
        <span>Записывать эту камеру, пока приложение открыто (хранится сутки; экран не должен гаснуть)</span>
      </label>
      <div class="seg" role="radiogroup" aria-label="Какая камера">
        <button type="button" role="radio" :aria-checked="facing === 'environment'" :class="{ on: facing === 'environment' }" @click="setFacing('environment')">Задняя</button>
        <button type="button" role="radio" :aria-checked="facing === 'user'" :class="{ on: facing === 'user' }" @click="setFacing('user')">Фронтальная</button>
      </div>
      <p v-if="state.cameraNote" class="small err">{{ state.cameraNote }}</p>
    </div>

    <div v-if="open" class="viewer" role="dialog" aria-modal="true" :aria-label="`Камера: ${open.name}`" @click.self="close">
      <div class="viewer-top">
        <b>{{ open.name }}</b>
        <button type="button" class="ghost close" aria-label="Закрыть" @click="close"><Icon name="close" :size="20" /></button>
      </div>
      <div class="frame">
        <img v-if="src && !failed" ref="streamImg" :class="{ waiting: loading }" :src="src" :alt="`Камера ${open.name}`" @load="loading = false" @error="failed = 'Поток прервался: камера выключилась или пропала связь.'" />
        <div v-if="loading && !failed" class="hint">Включаю камеру…</div>
        <div v-if="failed" class="hint">
          <span>{{ failed }}</span>
          <button type="button" class="small" @click="watch(open)">Ещё раз</button>
        </div>
      </div>
      <div v-if="isIp || open.kind === 'device'" class="viewer-bar">
        <button v-if="isIp" type="button" class="vbtn" :class="{ on: sound }" :aria-pressed="sound" @click="setSound(!sound)">
          {{ sound ? "🔊 Звук вкл" : "🔈 Звук" }}
        </button>
        <button v-if="isIp" type="button" class="vbtn" @click="snap">📸 Снимок</button>
        <button v-if="open.kind === 'device'" type="button" class="vbtn" @click="callDevice(open.id.replace(/^dev-/, ''))">🗣 Говорить</button>
        <button v-if="controllable && mic !== null" type="button" class="vbtn" :class="{ on: mic }" :aria-pressed="!!mic" @click="toggleMic">
          {{ mic ? "🎙 Микрофон камеры вкл" : "🎙 Микрофон камеры выкл" }}
        </button>
      </div>
      <div v-if="note" class="vnote small">{{ note }}</div>
      <audio v-if="audioSrc" :src="audioSrc" autoplay @error="note = 'Звук не пошёл: у камеры выключен микрофон или нет связи.'"></audio>
      <!-- IP-камера из приложения — пульт поворота прямо под видео -->
      <PtzPad v-if="open.kind === 'ip' && state.cameras?.ip.some((c) => c.id === open?.id)" :id="open.id" dark class="viewer-ptz" />
    </div>
  </div>
</template>

<style scoped>
.cams { padding: 16px; display: flex; flex-direction: column; gap: 14px; }
.head { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.head h3 { margin: 0; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 10px; }
.cam {
  display: flex; align-items: center; justify-content: flex-start; gap: 12px; text-align: left;
  min-height: 72px; padding: 12px 14px; border-radius: var(--radius);
}
.cam-ico {
  width: 42px; height: 42px; border-radius: 12px; flex: none; display: flex; align-items: center; justify-content: center;
  background: color-mix(in srgb, var(--accent) 22%, var(--surface)); color: var(--accent);
}
.cam-ico.pc { background: color-mix(in srgb, var(--ai) 22%, var(--surface)); color: var(--ai); }
.cam-ico.ip { background: color-mix(in srgb, var(--cool) 22%, var(--surface)); color: var(--cool); }
.cam-text { display: flex; flex-direction: column; min-width: 0; flex: 1; }
.cam-text small { color: var(--muted); font-size: 12.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.go { color: var(--muted); }
.ip-row { display: flex; align-items: center; gap: 10px; padding: 8px 0; border-top: 1px solid var(--line); flex-wrap: wrap; }
.rec-badge { color: var(--danger); font-weight: 600; }
.ip-row .cam-ico { width: 36px; height: 36px; border-radius: 10px; }
.add { align-self: flex-start; }
.ctl-wide { flex-basis: 100%; }
.ip-row button.on { border-color: var(--accent); color: var(--accent); }
.empty { display: flex; flex-direction: column; gap: 6px; }
.empty p { margin: 0; }
.card { padding: 14px 16px; border-radius: var(--radius); background: var(--surface); border: 1px solid var(--line); }
.form { display: flex; flex-direction: column; gap: 10px; }
.form p { margin: 0; }
.switch-row { display: flex; align-items: center; gap: 10px; min-height: 44px; cursor: pointer; }
.seg { display: inline-flex; gap: 4px; padding: 3px; border-radius: 12px; background: var(--surface-2); align-self: flex-start; }
.seg button { border: 0; box-shadow: none; background: transparent; padding: 6px 14px; border-radius: 9px; font-size: 13.5px; color: var(--muted); }
.seg button.on { background: var(--surface); color: var(--text); font-weight: 600; box-shadow: var(--shadow-sm); }
.err { color: var(--danger); }

.viewer {
  position: fixed; inset: 0; z-index: 50; display: flex; flex-direction: column;
  padding: calc(10px + var(--safe-top)) 10px calc(10px + var(--safe-bottom)); background: rgb(0 0 0 / 0.92); color: #fff;
}
.viewer-top { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 0 4px 8px; }
.viewer-ptz { padding-top: 10px; }
.viewer-bar { display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; padding-top: 10px; }
.vbtn { background: rgb(255 255 255 / 0.12); border-color: rgb(255 255 255 / 0.25); color: #fff; min-height: 44px; }
.vbtn.on { background: color-mix(in srgb, var(--accent) 45%, transparent); border-color: var(--accent); }
.vnote { text-align: center; color: #ddd; padding-top: 6px; }
.close { color: #fff; min-width: 44px; min-height: 44px; border-radius: 50%; }
.frame { position: relative; flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; }
/* подсказка под картинкой: пошли кадры — картинка её закрывает (load у MJPEG не во всех WebView) */
/* кадр растягивается на всё окно (у MJPEG 640×360 max-width не увеличивает — на ТВ было мелко) */
.frame img { position: relative; z-index: 1; width: 100%; height: 100%; object-fit: contain; border-radius: 10px; background: #000; }

.frame img.waiting { opacity: 0; }    /* пока нет кадра — видна подсказка «Включаю камеру…», а не чёрный прямоугольник */
.hint { position: absolute; z-index: 0; display: flex; flex-direction: column; align-items: center; gap: 10px; text-align: center; color: #ddd; padding: 20px; }
</style>

<style>
/* телевизор: картинка камеры на весь экран, надпись и кнопки — поверх неё; пульт поворота убран
   (стрелки пульта ТВ водят фокус). Не scoped: во Vue «:global(html.tv) .x» превращается в «html.tv». */
html.tv .cams .viewer { padding: 0; }
html.tv .cams .viewer-top { position: absolute; top: 12px; left: 16px; right: 16px; z-index: 3; text-shadow: 0 1px 4px #000; }
html.tv .cams .frame img { border-radius: 0; }
html.tv .cams .viewer-bar { position: absolute; left: 0; right: 0; bottom: 12px; z-index: 3; padding: 0; }
html.tv .cams .viewer-ptz { display: none; }
</style>
