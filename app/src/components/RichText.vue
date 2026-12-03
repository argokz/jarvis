<script setup lang="ts">
import { computed, ref } from "vue";
import { desktop } from "../lib/desktop";
import { parseBlocks } from "../lib/markdown";
import CamShot from "./CamShot.vue";
import Icon from "./Icon.vue";

const props = defineProps<{ text: string }>();
const blocks = computed(() => parseBlocks(props.text));
const copiedIdx = ref<number | null>(null);

async function copyCode(code: string, idx: number) {
  try {
    await navigator.clipboard?.writeText(code);
    copiedIdx.value = idx;
    setTimeout(() => {
      if (copiedIdx.value === idx) copiedIdx.value = null;
    }, 1800);
  } catch {
    /* буфер недоступен */
  }
}

function openUrl(url: string) {
  if (desktop.present) void desktop.open(url);
  else window.open(url, "_blank", "noopener,noreferrer");
}
</script>

<template>
  <div class="rich">
    <template v-for="(b, idx) in blocks" :key="idx">
      <p v-if="b.kind === 'paragraph'" class="p">
        <template v-for="(inl, j) in b.inlines" :key="j">
          <strong v-if="inl.kind === 'bold'">{{ inl.text }}</strong>
          <em v-else-if="inl.kind === 'italic'">{{ inl.text }}</em>
          <code v-else-if="inl.kind === 'code'" class="icode">{{ inl.text }}</code>
          <a v-else-if="inl.kind === 'link'" :href="inl.url" target="_blank" rel="noopener noreferrer" @click.prevent="openUrl(inl.url)">{{ inl.text }}</a>
          <template v-else>{{ inl.text }}</template>
        </template>
      </p>

      <component :is="`h${b.level + 2}`" v-else-if="b.kind === 'heading'" class="h">
        <template v-for="(inl, j) in b.inlines" :key="j">
          <code v-if="inl.kind === 'code'" class="icode">{{ inl.text }}</code>
          <template v-else>{{ inl.text }}</template>
        </template>
      </component>

      <blockquote v-else-if="b.kind === 'quote'" class="quote">
        <template v-for="(inl, j) in b.inlines" :key="j">
          <strong v-if="inl.kind === 'bold'">{{ inl.text }}</strong>
          <code v-else-if="inl.kind === 'code'" class="icode">{{ inl.text }}</code>
          <template v-else>{{ inl.text }}</template>
        </template>
      </blockquote>

      <component :is="b.ordered ? 'ol' : 'ul'" v-else-if="b.kind === 'list'" class="list">
        <li v-for="(item, k) in b.items" :key="k">
          <template v-for="(inl, j) in item" :key="j">
            <strong v-if="inl.kind === 'bold'">{{ inl.text }}</strong>
            <em v-else-if="inl.kind === 'italic'">{{ inl.text }}</em>
            <code v-else-if="inl.kind === 'code'" class="icode">{{ inl.text }}</code>
            <a v-else-if="inl.kind === 'link'" :href="inl.url" target="_blank" rel="noopener noreferrer" @click.prevent="openUrl(inl.url)">{{ inl.text }}</a>
            <template v-else>{{ inl.text }}</template>
          </template>
        </li>
      </component>

      <CamShot v-else-if="b.kind === 'cam'" :id="b.id" :caption="b.caption" />

      <div v-else-if="b.kind === 'code'" class="codeblock">
        <div class="codehead">
          <span class="lang">{{ b.lang || "код" }}</span>
          <button type="button" class="ghost copybtn" @click="copyCode(b.code, idx)">
            <Icon :name="copiedIdx === idx ? 'check' : 'copy'" :size="14" />
            <span>{{ copiedIdx === idx ? "Скопировано" : "Копировать" }}</span>
          </button>
        </div>
        <pre><code>{{ b.code }}</code></pre>
      </div>
    </template>
  </div>
</template>

<style scoped>
.rich { display: flex; flex-direction: column; gap: 8px; line-height: 1.5; }
.p { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.h { margin: 4px 0 0; font-size: 15px; font-weight: 650; }
.list { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 4px; }
.list li { overflow-wrap: anywhere; }
.quote {
  margin: 0; padding: 6px 12px; border-left: 3px solid var(--accent);
  background: color-mix(in srgb, var(--surface-2) 65%, transparent); border-radius: 0 8px 8px 0;
  white-space: pre-wrap;
}
.icode {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.88em;
  padding: 1px 6px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--text) 10%, transparent);
}
a { color: var(--accent); text-decoration: underline; text-underline-offset: 2px; }
.codeblock {
  border: 1px solid var(--line-strong);
  border-radius: 11px;
  overflow: hidden;
  background: color-mix(in srgb, var(--bg) 72%, var(--surface));
}
.codehead {
  display: flex; justify-content: space-between; align-items: center;
  padding: 4px 8px 4px 12px;
  border-bottom: 1px solid var(--line);
  background: color-mix(in srgb, var(--surface-2) 65%, transparent);
  font-size: 12px; color: var(--muted);
}
.lang { font-family: ui-monospace, monospace; text-transform: lowercase; }
.copybtn { padding: 4px 8px; min-height: 28px; font-size: 12px; border-radius: 7px; color: var(--muted); }
.copybtn:hover { color: var(--text); }
pre {
  margin: 0; padding: 10px 12px; overflow-x: auto;
  font: 13px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
</style>
