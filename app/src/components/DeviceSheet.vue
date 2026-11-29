<script setup lang="ts">
/**
 * Карточка устройства: управление, пульт телевизора Android TV, голос, название и комната.
 * На телефоне выезжает снизу, на широком экране — окно по центру.
 */
import { computed, nextTick, reactive, ref, watch } from "vue";
import type { HomeItem } from "../lib/api";
import { commandName, deviceStep, iconOf, isPress, levelOf, stateText } from "../lib/home";
import { ALIAS_LEN, ALIAS_MAX, aliasProblem, NAME_LEN, NEW_ROOM, readable, ROOM_LEN, settingsPatch, tidy } from "../lib/names";
import { keepFocus, useSheet } from "../lib/sheet";
import { createCommand, homeAct, homeApp, homeExpose, homeRemote, homeSay, homeSettings, state } from "../lib/state";
import Icon from "./Icon.vue";

const props = defineProps<{ item: HomeItem }>();
const emit = defineEmits<{ close: [] }>();
const sheetEl = ref<HTMLElement>();
const nameEl = ref<HTMLInputElement>();
const aliasEl = ref<HTMLInputElement>();
const newRoomEl = ref<HTMLInputElement>();

const TV_APPS = ["YouTube", "Кинопоиск", "VK Видео", "Rutube", "Иви", "Okko", "Wink", "ТВ"];

const dev = computed(() => state.home?.items.find((i) => i.entity_id === props.item.entity_id) ?? props.item);
const owner = computed(() => state.role === "owner");
const form = reactive({
  name: "", room: "", newRoom: "", alias: "", phrase: "", turn: "on" as "on" | "off", say: "", tvQuery: "",
});
const note = ref("");
const busy = ref(false);
const assistant = computed(() => state.report?.name || state.assistant || "Джарвис");
const level = computed(() => levelOf(dev.value));
const rooms = computed(() => state.home?.rooms ?? []);
const aliases = computed(() => dev.value.aliases ?? []);
const aliasError = computed(() => aliasProblem(form.alias, dev.value, state.home?.items ?? []));
const aliasFull = computed(() => aliases.value.length >= ALIAS_MAX);
const settings = computed(() => settingsPatch(dev.value, form, rooms.value, state.home?.items ?? []));
const dirty = computed(() => !settings.value.error && Object.keys(settings.value.patch).length > 0);

useSheet(sheetEl, {
  close: () => emit("close"),
  top: () => true,
  drafts: () => [form.say, form.alias, form.phrase, form.newRoom, form.tvQuery],
});

function fill() {
  Object.assign(form, { name: dev.value.name, room: dev.value.area_id ?? "", newRoom: "" });
}
watch(
  () => dev.value.entity_id,
  () => {
    fill();
    Object.assign(form, { alias: "", phrase: "", tvQuery: "" });
    note.value = "";
  },
  { immediate: true },
);
watch(
  () => [dev.value.name, dev.value.area_id ?? ""] as const,
  (_now, [name, room]) => {
    if (tidy(form.name) === tidy(name) && form.room === room) fill();
  },
);
watch(
  () => form.room,
  async (room) => {
    if (room !== NEW_ROOM) return;
    await nextTick();
    newRoomEl.value?.focus();
  },
);

async function run(job: () => Promise<string>, done: string, focus?: () => HTMLElement | undefined) {
  if (busy.value) return;
  busy.value = true;
  note.value = "";
  try {
    const error = await job();
    note.value = error ? `❌ ${readable(error)}` : done ? `✅ ${done}` : "";
  } finally {
    busy.value = false;
  }
  await nextTick();
  keepFocus(sheetEl.value, focus?.());
}

async function pressRemote(cmd: string) {
  const error = await homeRemote(dev.value, cmd);
  if (error) note.value = `❌ ${readable(error)}`;
}

function launchApp(app: string) {
  const target = app.trim();
  if (!target) return;
  void run(async () => {
    const r = await homeApp(dev.value, target);
    if (!r.error && target === form.tvQuery.trim()) form.tvQuery = "";
    if (!r.error && r.title) note.value = `✅ Открыто на ТВ: ${r.title}`;
    return r.error;
  }, `Открыто на ТВ: ${target}`);
}

function save() {
  if (!dirty.value) return;
  const patch = settings.value.patch;
  void run(
    async () => {
      const error = await homeSettings(dev.value, patch);
      if (!error) fill();
      return error;
    },
    "Сохранено",
    () => nameEl.value,
  );
}
function addAlias() {
  const name = tidy(form.alias);
  if (!name || aliasError.value) return;
  void run(
    async () => {
      const error = await homeSettings(dev.value, { aliases: [...aliases.value, name] });
      if (!error) form.alias = "";
      return error;
    },
    `Теперь можно сказать «${name}»`,
    () => aliasEl.value,
  );
}
const dropAlias = (name: string) =>
  run(() => homeSettings(dev.value, { aliases: aliases.value.filter((a) => a !== name) }), `Имя «${name}» убрано`, () => aliasEl.value);
function expose(e: Event) {
  const box = e.target as HTMLInputElement;
  const on = box.checked;
  void run(
    async () => {
      const error = await homeExpose(dev.value, on);
      box.checked = dev.value.exposed;
      return error;
    },
    on ? "Ассистент управляет устройством" : "Голосом этим устройством больше не управлять",
  );
}
const addPhrase = () => {
  const phrase = form.phrase.trim();
  if (!phrase) return;
  void run(async () => {
    const error = await createCommand(commandName(phrase), [phrase], [deviceStep(dev.value, form.turn)]);
    if (!error) form.phrase = "";
    return error;
  }, `Команда сохранена: «${assistant.value}, ${phrase}»`);
};
const say = () => {
  const text = form.say.trim();
  if (!text) return;
  void run(async () => {
    const error = await homeSay(dev.value, text);
    if (!error) form.say = "";
    return error;
  }, "Сказано");
};
function slide(e: Event) {
  if (level.value) void homeAct(dev.value, level.value.action, Number((e.target as HTMLInputElement).value));
}
function warm(e: Event) {
  const v = Number((e.target as HTMLInputElement).value);
  if (v) void homeAct(dev.value, "temperature", v);
}
</script>

<template>
  <div class="veil" @click.self="emit('close')">
    <section ref="sheetEl" class="sheet scroll" role="dialog" aria-modal="true" :aria-label="dev.name" tabindex="-1">
      <header>
        <span class="icon" aria-hidden="true">{{ iconOf(dev) }}</span>
        <div class="title">
          <b>{{ dev.name }}</b>
          <span class="small muted">{{ [dev.area || "Без комнаты", stateText(dev)].filter(Boolean).join(" · ") }}</span>
        </div>
        <button class="close ghost" aria-label="Закрыть" @click="emit('close')">
          <Icon name="close" :size="18" />
        </button>
      </header>

      <div v-if="dev.control && dev.available" class="block">
        <div class="row">
          <button v-if="isPress(dev)" class="primary big" @click="homeAct(dev, 'on')">Нажать</button>
          <button v-else class="big" :class="{ primary: dev.on }" @click="homeAct(dev, dev.on ? 'off' : 'on')">
            {{ dev.on ? "Выключить" : "Включить" }}
          </button>
          <button v-if="dev.domain === 'media_player'" class="big" aria-label="Пауза или продолжить" @click="homeAct(dev, 'play_pause')">⏯</button>
        </div>
        <label v-if="level" class="field">
          <span class="small muted">{{ { brightness: "Яркость", volume: "Громкость", position: "Положение" }[level.action] }}: {{ level.value }}%</span>
          <input type="range" :min="level.action === 'brightness' ? 1 : 0" max="100" :value="level.value" @change="slide" />
        </label>
        <label v-if="dev.domain === 'climate'" class="field">
          <span class="small muted">Температура, °C</span>
          <input type="number" min="5" max="35" step="0.5" :value="dev.temperature ?? ''" @change="warm" />
        </label>
      </div>
      <div v-else-if="dev.control" class="block small muted">Устройство не на связи.</div>

      <!-- Пульт и приложения телевизора Android TV -->
      <template v-if="dev.domain === 'remote' && dev.available">
        <div class="block remote-block">
          <b>Пульт телевизора</b>
          <div class="vol-strip">
            <button type="button" title="Тише" aria-label="Громкость тише" @click="pressRemote('vol_down')">🔉 −</button>
            <button type="button" title="Без звука" aria-label="Без звука" @click="pressRemote('mute')">🔇</button>
            <button type="button" title="Громче" aria-label="Громкость громче" @click="pressRemote('vol_up')">🔊 +</button>
            <button type="button" title="Пауза / Продолжить" aria-label="Пауза или продолжить" @click="pressRemote('play_pause')">⏯</button>
          </div>

          <div class="dpad" role="group" aria-label="Крестовина пульта">
            <span class="empty-cell"></span>
            <button type="button" aria-label="Вверх" @click="pressRemote('up')">▲</button>
            <span class="empty-cell"></span>
            <button type="button" aria-label="Влево" @click="pressRemote('left')">◀</button>
            <button type="button" class="ok-btn primary" aria-label="Выбрать (OK)" @click="pressRemote('ok')">OK</button>
            <button type="button" aria-label="Вправо" @click="pressRemote('right')">▶</button>
            <span class="empty-cell"></span>
            <button type="button" aria-label="Вниз" @click="pressRemote('down')">▼</button>
            <span class="empty-cell"></span>
          </div>

          <div class="nav-strip">
            <button type="button" class="small" @click="pressRemote('back')">← Назад</button>
            <button type="button" class="small" @click="pressRemote('home')">⌂ Домой</button>
            <button type="button" class="small" @click="pressRemote('menu')">☰ Меню</button>
            <button type="button" class="small" @click="pressRemote('input')">📺 Вход</button>
          </div>
        </div>

        <div class="block">
          <b>Приложения и YouTube на ТВ</b>
          <div class="app-grid">
            <button v-for="app in TV_APPS" :key="app" type="button" class="small app-pill" :disabled="busy" @click="launchApp(app)">
              {{ app }}
            </button>
          </div>
          <form class="row" @submit.prevent="launchApp(form.tvQuery)">
            <input
              v-model="form.tvQuery" placeholder="Видео на YouTube или ссылка https://…" maxlength="300"
              aria-label="Видео YouTube или ссылка для телевизора"
            />
            <button class="primary" :disabled="busy || !form.tvQuery.trim()">На ТВ</button>
          </form>
        </div>
      </template>

      <form v-if="dev.speaks && dev.available" class="block" @submit.prevent="say">
        <b>Сказать на колонке</b>
        <div class="row">
          <input v-model="form.say" placeholder="Например: ужин готов" maxlength="300" aria-label="Что сказать на колонке" />
          <button :disabled="busy || !form.say.trim()">Сказать</button>
        </div>
      </form>

      <div v-if="dev.control && owner" class="block">
        <b>Голос</b>
        <label class="check">
          <input type="checkbox" :checked="dev.exposed" :disabled="busy" @change="expose" />
          <span>Ассистент управляет этим устройством</span>
        </label>
        <template v-if="dev.exposed">
          <div class="small muted">Как ещё называть: «{{ assistant }}, включи {{ aliases[0] ?? "…" }}»</div>
          <div v-if="aliases.length" class="chips" aria-label="Имена для голоса" role="list">
            <span v-for="a in aliases" :key="a" class="chip" role="listitem">
              {{ a }} <button type="button" :aria-label="`Убрать имя ${a}`" :disabled="busy" @click="dropAlias(a)">✕</button>
            </span>
          </div>
          <form class="row" @submit.prevent="addAlias">
            <input
              ref="aliasEl" v-model="form.alias" :placeholder="aliasFull ? 'Имён уже достаточно' : 'Например: торшер'" :maxlength="ALIAS_LEN"
              aria-label="Новое имя для голоса" :disabled="aliasFull" :aria-invalid="!!aliasError && !!form.alias.trim()"
              aria-describedby="device-alias-msg" enterkeyhint="done" autocomplete="off"
            />
            <button :disabled="busy || aliasFull || !form.alias.trim() || !!aliasError">Добавить</button>
          </form>
          <div v-if="aliasError && (aliasFull || form.alias.trim())" id="device-alias-msg" class="small warn">{{ aliasError }}</div>

          <template v-if="!isPress(dev) && dev.domain !== 'climate'">
            <div class="small muted sep">
              Своя фраза — срабатывает сразу, без модели: «{{ assistant }}, {{ form.phrase.trim() || "уютный свет" }}»
            </div>
            <form class="row" @submit.prevent="addPhrase">
              <input v-model="form.phrase" placeholder="Фраза" maxlength="60" aria-label="Фраза команды" />
              <select v-model="form.turn" aria-label="Что сделать">
                <option value="on">включить</option>
                <option value="off">выключить</option>
              </select>
              <button :disabled="busy || !form.phrase.trim()">Создать</button>
            </form>
          </template>
        </template>
        <div v-else class="small muted">Пока тумблер выключен, голосом и сценариями этим устройством управлять нельзя.</div>
      </div>

      <form v-if="owner" class="block" @submit.prevent="save">
        <b>Название и комната</b>
        <label class="field">
          <span class="small muted">Название</span>
          <input
            ref="nameEl" v-model="form.name" :maxlength="NAME_LEN" autocomplete="off" enterkeyhint="done"
            :aria-invalid="!!settings.error" aria-describedby="device-settings-msg"
          />
        </label>
        <label class="field">
          <span class="small muted">Комната</span>
          <select v-model="form.room" aria-describedby="device-settings-msg">
            <option value="">Без комнаты</option>
            <option v-for="r in rooms" :key="r.id" :value="r.id">{{ r.name }}</option>
            <option :value="NEW_ROOM">Новая комната…</option>
          </select>
        </label>
        <label v-if="form.room === NEW_ROOM" class="field">
          <span class="small muted">Название новой комнаты</span>
          <input
            ref="newRoomEl" v-model="form.newRoom" placeholder="Например: Балкон" :maxlength="ROOM_LEN" required
            autocomplete="off" enterkeyhint="done" aria-describedby="device-settings-msg"
          />
        </label>
        <div
          v-if="settings.error || settings.hint" id="device-settings-msg" class="small"
          :class="settings.error ? 'warn' : 'muted'"
        >
          {{ settings.error || settings.hint }}
        </div>
        <button class="primary" :disabled="busy || !dirty">{{ busy ? "Сохраняю…" : "Сохранить" }}</button>
      </form>

      <div class="small status" :class="{ note }" role="status" aria-live="polite">{{ note }}</div>
    </section>
  </div>
</template>

<style scoped>
.veil { position: fixed; inset: 0; z-index: 20; background: rgba(0, 0, 0, 0.55); display: flex; align-items: flex-end; justify-content: center; }
.sheet {
  width: 100%; max-width: 520px; max-height: 88dvh;
  background: var(--surface); border: 1px solid var(--line); border-radius: 20px 20px 0 0;
  padding: 14px 16px calc(18px + env(safe-area-inset-bottom));
  display: flex; flex-direction: column; gap: 14px;
  animation: rise var(--motion);
}
@keyframes rise { from { transform: translateY(24px); opacity: 0; } }
@media (min-width: 700px) {
  .veil { align-items: center; }
  .sheet { border-radius: 20px; }
}
header { display: flex; align-items: center; gap: 12px; }
header .icon { font-size: 28px; }
.title { flex: 1; min-width: 0; display: flex; flex-direction: column; overflow-wrap: anywhere; }
.close { min-width: 40px; min-height: 40px; border-radius: 50%; padding: 0; color: var(--muted); }
.block { display: flex; flex-direction: column; gap: 9px; padding-top: 12px; border-top: 1px solid var(--line); }
.row { display: flex; gap: 8px; flex-wrap: wrap; }
.row input { flex: 1; min-width: 140px; }
.big { min-height: 46px; flex: 1; }
.field { display: flex; flex-direction: column; gap: 4px; }
.field input[type="range"] { padding: 0; border: 0; height: 32px; accent-color: var(--accent); }
.check { display: flex; align-items: center; gap: 10px; min-height: 44px; cursor: pointer; }

/* Пульт телевизора */
.remote-block { gap: 10px; }
.vol-strip, .nav-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 7px; }
.dpad {
  display: grid;
  grid-template-columns: repeat(3, 56px);
  grid-template-rows: repeat(3, 52px);
  gap: 7px;
  justify-content: center;
  margin: 2px auto;
}
.dpad button { border-radius: 14px; font-size: 16px; min-height: 52px; padding: 0; }
.dpad .ok-btn { border-radius: 50%; font-weight: 700; font-size: 14px; }
.app-grid { display: flex; flex-wrap: wrap; gap: 7px; }
.app-pill { border-radius: 999px; min-height: 36px; padding: 0 13px; }

.chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 4px 2px 10px; border-radius: 999px; background: var(--surface-2); font-size: 13px;
}
.chip button { border: 0; box-shadow: none; background: none; padding: 4px 7px; min-width: 28px; min-height: 28px; }
.sep { margin-top: 6px; }
.note { padding: 8px 10px; border-radius: 10px; background: var(--surface-2); }
.status:empty { margin-top: -14px; }
.warn { color: var(--danger); }
button { min-height: 42px; }
</style>
