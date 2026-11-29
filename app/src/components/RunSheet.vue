<script setup lang="ts">
/**
 * Карточка запуска Claude Code: что делает агент, сколько потрачено, а после работы — факты ядра
 * (файлы, тесты, флаги), отчёт агента, diff и одно подтверждение на отправку. Открывается поверх
 * карточки проекта; закрыли — вернулись к проекту.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { ShipMode } from "../lib/api";
import {
  CAN_CONTINUE, costShare, costText, elapsed, flagText, isActive, lastSeq, pinOf, reasonText, safeUrl, SHIP_LABEL, skippedText,
  spent, stateLabel, stateTone, STEP_ICON, testsBadge,
} from "../lib/code";
import { time } from "../lib/format";
import { useSheet } from "../lib/sheet";
import { cancelRun, continueRun, discardRun, proposeRun, state } from "../lib/state";
import ConfirmCard from "./ConfirmCard.vue";
import DiffView from "./DiffView.vue";

type Panel = "" | "continue" | "more" | "discard" | "cancel";
const MODES: ShipMode[] = ["commit", "push", "pr"];

const run = computed(() => state.runs[state.runSheet]);
const steps = computed(() => state.steps[state.runSheet] ?? []);
const pin = computed(() => pinOf(state.projects.find((p) => p.id === run.value?.project)));
const confirm = computed(() =>
  run.value?.confirm_id ? state.confirmations.find((c) => c.id === run.value!.confirm_id) : undefined,
);
const active = computed(() => !!run.value && isActive(run.value));
const facts = computed(() => !!run.value && ["review", "blocked", "shipping", "shipped"].includes(run.value.state));
const ended = computed(() => !!run.value && ["failed", "cancelled", "interrupted", "empty"].includes(run.value.state));
const tests = computed(() => testsBadge(run.value?.tests));
const prUrl = computed(() => safeUrl(run.value?.pr_url));
const share = computed(() => (run.value ? Math.round(costShare(run.value) * 100) : 0));
const costLabel = computed(() => (run.value && spent(run.value).approx ? "Потрачено примерно" : "Потрачено"));

const panel = ref<Panel>("");
const followUp = ref("");
const mode = ref<ShipMode>("commit");
const showDiff = ref(false);
const note = ref("");
const busy = ref(false);
const now = ref(Date.now() / 1000);
const sheetEl = ref<HTMLElement>();
const feed = ref<HTMLElement>();
const pinned = ref(true); // лента прижата к низу — новые шаги прокручиваются сами
const unseen = ref(false);

let tick: ReturnType<typeof setInterval> | undefined;
onMounted(() => {
  tick = setInterval(() => (now.value = Date.now() / 1000), 1000);
  void nextTick(toBottom);
});
onBeforeUnmount(() => clearInterval(tick));

watch(
  () => state.runSheet,
  () => {
    panel.value = "";
    note.value = "";
    showDiff.value = false;
    pinned.value = true;
    void nextTick(toBottom);
  },
);
watch(
  () => run.value?.ship_mode,
  (m) => (mode.value = m ?? "commit"),
  { immediate: true },
);
// по номеру последнего шага, а не по длине: после 300 шагов длина больше не меняется
watch(
  () => lastSeq(steps.value),
  async () => {
    await nextTick();
    if (pinned.value) toBottom();
    else unseen.value = true;
  },
);

function toBottom() {
  if (!feed.value) return;
  feed.value.scrollTop = feed.value.scrollHeight;
  pinned.value = true;
  unseen.value = false;
}
function scrolled() {
  const el = feed.value;
  if (!el) return;
  pinned.value = el.scrollTop + el.clientHeight >= el.scrollHeight - 24;
  if (pinned.value) unseen.value = false;
}

const close = () => (state.runSheet = "");
useSheet(sheetEl, { close, top: () => true, drafts: () => [followUp.value] });

async function act(job: () => Promise<string>, done = "") {
  busy.value = true;
  note.value = "";
  try {
    const error = await job();
    note.value = error ? `❌ ${error}` : done;
    if (!error) panel.value = "";
    return !error;
  } finally {
    busy.value = false;
  }
}
const stop = () => act(() => cancelRun(run.value!.id), "Останавливаю…");
const discard = () => act(() => discardRun(run.value!.id), "Запуск выброшен");
const resend = () => act(() => proposeRun(run.value!.id, mode.value), "Подтверждение отправлено");
async function sendFollowUp() {
  const task = followUp.value.trim();
  if (!task) return;
  if (await act(() => continueRun(run.value!.id, task), "Доработка запущена")) followUp.value = "";
}
const toggle = (p: Panel) => (panel.value = panel.value === p ? "" : p);
const sha = (s: string) => (s ? s.slice(0, 8) : "—");
</script>

<template>
  <div class="veil" @click.self="close">
    <section ref="sheetEl" class="sheet scroll" role="dialog" aria-modal="true" aria-label="Запуск Claude Code" tabindex="-1">
      <header>
        <div class="title">
          <span class="small muted">Claude Code · {{ run?.project ?? "запуск" }}</span>
          <b class="task">{{ run?.task ?? "Загружаю…" }}</b>
        </div>
        <button class="close" aria-label="Закрыть" @click="close">✕</button>
      </header>

      <template v-if="run">
        <div class="line">
          <span class="badge" :class="stateTone(run.state)">{{ stateLabel(run.state) }}</span>
          <code v-if="run.branch" class="small">{{ run.branch }}</code>
          <span class="small muted">база {{ sha(run.base_sha) }}</span>
        </div>
        <div v-if="run.base_fallback" class="small warn">База локальная — fetch не удался: копия может отставать от GitHub.</div>
        <div class="sr" aria-live="polite">{{ stateLabel(run.state) }}</div>

        <div class="meter">
          <div class="small muted">
            {{ elapsed(run, now) }} · ходов {{ run.turns }} · {{ costText(run) }}
          </div>
          <div
            class="bar" role="progressbar" :aria-label="costLabel" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="share"
            :aria-valuetext="costText(run)"
          ><i :class="{ est: active }" :style="{ width: `${share}%` }"></i></div>
        </div>

        <!-- остановлен ядром: секрет или подмена .git — отправлять нельзя -->
        <div v-if="run.state === 'blocked'" class="card stop">
          <b>⛔ Отправка невозможна</b>
          <div class="small">{{ reasonText(run) }}</div>
        </div>
        <div v-else-if="ended" class="card" :class="{ stop: run.state === 'failed' }">
          <div class="small">{{ reasonText(run) }}</div>
        </div>
        <div v-else-if="run.error" class="card stop small">{{ run.error }}</div>

        <!-- факты ядра — раньше слов агента -->
        <div v-if="facts" class="block">
          <div class="line">
            <b>Файлов {{ run.files.length }}</b>
            <span class="small"><span class="plus">+{{ run.added }}</span> / <span class="minus">−{{ run.removed }}</span></span>
            <span class="badge" :class="tests.tone">{{ tests.text }}</span>
          </div>
          <details v-if="run.tests.tail" class="tail">
            <summary class="small">Вывод тестов</summary>
            <pre>{{ run.tests.tail }}</pre>
          </details>
          <div v-for="f in run.flags" :key="f" class="flag small" :class="{ danger: f === 'secret' || f === 'core_protected' }">{{ flagText(f) }}</div>
          <details v-if="run.skipped.length" class="small">
            <summary>Не попадут в коммит: {{ run.skipped.length }}</summary>
            <div v-for="(s, i) in run.skipped" :key="i" class="mono">{{ skippedText(s) }}</div>
          </details>
        </div>

        <div v-if="run.state === 'shipped'" class="block">
          <div class="small">Коммит <code>{{ sha(run.commit_sha) }}</code>{{ run.pushed ? " · отправлен на GitHub" : " · только локально" }}</div>
          <a v-if="prUrl" class="button primary" :href="prUrl" target="_blank" rel="noopener noreferrer">Открыть PR</a>
        </div>

        <ConfirmCard v-if="confirm" :c="confirm" in-run />
        <div v-else-if="run.state === 'review'" class="block">
          <div class="small muted">
            {{ run.ship_declined ? "Вы отклонили отправку." : run.error ? "Отправка остановилась на полпути." : "Подтверждение истекло или ещё не создано." }}
          </div>
          <button class="primary" :disabled="busy" @click="resend">{{ run.error ? "Повторить" : "Отправить снова" }}</button>
        </div>

        <div v-if="run.summary" class="block">
          <b>Отчёт агента</b>
          <span class="small muted">со слов Claude Code — факты выше посчитало ядро</span>
          <div class="report">{{ run.summary }}</div>
        </div>

        <div v-if="facts && run.files.length" class="block">
          <b>Изменения</b>
          <DiffView :run-id="run.id" :files="run.files" />
        </div>
        <div v-else-if="ended && showDiff" class="block">
          <b>Изменения</b>
          <DiffView :run-id="run.id" :files="run.files" />
        </div>

        <div class="block">
          <b>Шаги</b>
          <div class="feedwrap">
            <div ref="feed" class="feed" @scroll="scrolled">
              <div v-if="!steps.length" class="small muted">Шагов пока нет.</div>
              <div v-for="s in steps" :key="s.seq" class="step" :class="{ bad: s.ok === false || s.kind === 'denied' }">
                <span class="ic" aria-hidden="true">{{ STEP_ICON[s.kind] ?? "•" }}</span>
                <div class="body">
                  <div class="what">{{ s.title }}</div>
                  <div v-if="s.detail" class="small muted detail">{{ s.detail }}</div>
                </div>
                <span class="small muted when">{{ time(s.ts) }}</span>
              </div>
            </div>
            <button v-if="unseen" class="newer small" @click="toBottom">↓ новые шаги</button>
          </div>
        </div>

        <!-- доработка, режим отправки, выброс и остановка — с местным «Точно?» -->
        <form v-if="panel === 'continue'" class="block" @submit.prevent="sendFollowUp">
          <b>Доработать</b>
          <textarea v-model="followUp" rows="4" maxlength="4000" placeholder="Что поправить или доделать" aria-label="Что доработать"></textarea>
          <span class="small muted">Новая сессия в той же копии: предыдущее предложение отменится, потом снова тесты и проверка.</span>
          <button class="primary" :disabled="busy || !followUp.trim()">Отправить на доработку</button>
        </form>
        <div v-if="panel === 'more'" class="block">
          <b>Как отправить</b>
          <div class="seg" role="radiogroup" aria-label="Режим отправки">
            <button
              v-for="m in MODES" :key="m" type="button" role="radio" :aria-checked="mode === m"
              :class="{ on: mode === m }" :disabled="m !== 'commit' && pin?.can_push === false" @click="mode = m"
            >
              {{ SHIP_LABEL[m] }}
            </button>
          </div>
          <button class="primary" :disabled="busy" @click="resend">Отправить снова</button>
          <button class="danger" :disabled="busy" @click="panel = 'discard'">Выбросить</button>
        </div>
        <div v-if="panel === 'discard'" class="block confirmbox" role="alertdialog" aria-label="Выбросить запуск">
          <b>Точно выбросить?</b>
          <span class="small">Копия с правками удалится{{ run.pushed ? ", ветка на GitHub останется" : " вместе с веткой" }}. Это не отменить.</span>
          <div class="row">
            <button class="danger" :disabled="busy" @click="discard">Выбросить</button>
            <button :disabled="busy" @click="panel = ''">Нет</button>
          </div>
        </div>

        <div v-if="note" class="small note" role="status">{{ note }}</div>

        <div class="actions">
          <template v-if="active && run.state !== 'shipping'">
            <template v-if="panel === 'cancel'">
              <span class="small">Остановить запуск?</span>
              <button class="danger" :disabled="busy || run.state === 'cancelling'" @click="stop">Да, остановить</button>
              <button :disabled="busy" @click="panel = ''">Нет</button>
            </template>
            <button v-else class="danger" :disabled="run.state === 'cancelling'" @click="panel = 'cancel'">Остановить</button>
          </template>
          <template v-else-if="CAN_CONTINUE.has(run.state)">
            <button :class="{ on: panel === 'continue' }" @click="toggle('continue')">Доработать</button>
            <button v-if="ended" :class="{ on: showDiff }" @click="showDiff = !showDiff">Показать diff</button>
            <button v-if="run.state === 'review'" aria-label="Ещё" :class="{ on: panel === 'more' }" @click="toggle('more')">⋯</button>
            <button v-else class="danger" @click="panel = 'discard'">Выбросить</button>
          </template>
        </div>
      </template>
    </section>
  </div>
</template>

<style scoped>
.veil { position: fixed; inset: 0; z-index: 21; background: rgba(0, 0, 0, .55); display: flex; align-items: flex-end; justify-content: center; }
.sheet {
  width: 100%; max-width: 760px; max-height: 88dvh; outline: none;
  background: var(--surface); border: 1px solid var(--line); border-radius: 20px 20px 0 0;
  padding: 14px 16px 0;
  display: flex; flex-direction: column; gap: 12px;
  animation: rise var(--motion);
}
@keyframes rise { from { transform: translateY(24px); opacity: 0; } }
@media (min-width: 700px) {
  .veil { align-items: center; }
  .sheet { border-radius: 20px; }
}
@media (prefers-reduced-motion: reduce) { .sheet { animation: none; } }
header { display: flex; align-items: flex-start; gap: 12px; }
.title { flex: 1; min-width: 0; display: flex; flex-direction: column; overflow-wrap: anywhere; }
.task { display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.close { min-width: 44px; min-height: 44px; border-radius: 50%; padding: 0; flex: none; }
.line { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.line code { overflow-wrap: anywhere; }
.badge.ai { color: var(--ai); }
.badge.warn { color: var(--warn); }
.badge.danger { color: var(--danger); }
.badge.ok { color: var(--ok); }
.warn { color: var(--warn); }
.sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
.meter { display: flex; flex-direction: column; gap: 6px; }
.bar { height: 6px; border-radius: 999px; background: var(--surface-2); overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--ai); transition: width var(--motion); }
/* оценка по ходу работы — полоска приглушена, точный итог — полный цвет */
.bar i.est { opacity: .7; }
.card.stop { border-color: var(--danger); background: color-mix(in srgb, var(--danger) 10%, var(--surface)); display: flex; flex-direction: column; gap: 4px; }
.block { display: flex; flex-direction: column; gap: 8px; padding-top: 12px; border-top: 1px solid var(--line); min-width: 0; }
.block > button, .block > .button { align-self: flex-start; }
.plus { color: var(--ok); }
.minus { color: var(--danger); }
.flag { padding: 6px 10px; border-radius: 8px; background: color-mix(in srgb, var(--warn) 14%, transparent); }
.flag.danger { background: color-mix(in srgb, var(--danger) 16%, transparent); }
.mono, pre { font-family: ui-monospace, monospace; font-size: 12px; overflow-wrap: anywhere; }
.tail pre { white-space: pre-wrap; background: var(--surface-2); padding: 8px; border-radius: 8px; max-height: 200px; overflow: auto; margin: 6px 0 0; }
details > summary { cursor: pointer; min-height: 44px; display: flex; align-items: center; gap: 6px; list-style: none; }
details > summary::-webkit-details-marker { display: none; }
details > summary::before { content: "▸"; color: var(--muted); }
details[open] > summary::before { content: "▾"; }
.report { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 14px; background: var(--surface-2); padding: 10px 12px; border-radius: 10px; }
.feedwrap { position: relative; }
.feed { max-height: 40dvh; overflow-y: auto; border: 1px solid var(--line); border-radius: 10px; padding: 0 10px; }
.step { display: flex; gap: 10px; padding: 8px 2px; border-bottom: 1px solid var(--line); }
.step:last-child { border-bottom: 0; }
.step .body { min-width: 0; flex: 1; overflow-wrap: anywhere; }
.step.bad .what { color: var(--danger); }
.ic { width: 24px; text-align: center; font-size: 16px; flex: none; }
.what { font-weight: 500; }
.detail { font-family: ui-monospace, monospace; font-size: 12px; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; }
.when { flex: none; white-space: nowrap; }
.newer { position: absolute; left: 50%; bottom: 8px; transform: translateX(-50%); border-radius: 999px; min-height: 36px; background: var(--surface-2); border-color: var(--ai); }
textarea { resize: vertical; }
.seg { display: flex; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
.seg button { flex: 1; border: 0; border-radius: 0; min-height: 44px; }
.seg button + button { border-left: 1px solid var(--line); }
.seg button.on { background: var(--surface-2); color: var(--accent); font-weight: 600; }
.confirmbox { border: 1px solid var(--danger); border-radius: 12px; padding: 12px; }
.row { display: flex; gap: 8px; flex-wrap: wrap; }
.note { padding: 8px 10px; border-radius: 10px; background: var(--surface-2); }
/* действия прилипают к низу карточки: «Остановить» всегда под пальцем */
.actions {
  position: sticky; bottom: 0; display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
  background: var(--surface); border-top: 1px solid var(--line);
  padding: 10px 0 calc(14px + env(safe-area-inset-bottom)); margin-top: auto;
}
.actions:empty { border-top: 0; padding-top: 0; }
.actions button.on { border-color: var(--accent); }
button, .button { min-height: 44px; }
.button { display: inline-flex; align-items: center; padding: 8px 14px; border-radius: 10px; text-decoration: none; background: var(--accent); color: var(--accent-text); }
</style>
