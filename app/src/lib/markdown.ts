/**
 * Безопасный разбор облегчённого Markdown в структуру узлов без v-html (исключает XSS).
 * Поддерживает блоки кода ```lang ... ```, заголовки, списки, цитаты, **жирный**, *курсив*, `код` и http(s)-ссылки.
 */

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "bold"; text: string }
  | { kind: "italic"; text: string }
  | { kind: "code"; text: string }
  | { kind: "link"; text: string; url: string };

export type Block =
  | { kind: "paragraph"; inlines: Inline[] }
  | { kind: "heading"; level: 1 | 2 | 3; inlines: Inline[] }
  | { kind: "code"; lang: string; code: string }
  | { kind: "list"; ordered: boolean; items: Inline[][] }
  | { kind: "quote"; inlines: Inline[] }
  | { kind: "cam"; id: string; caption: string };   // [[cam:ID]] подпись — кадр события камеры

const CAM_LINE = /^\s*(?:[-*•]\s+)?\[\[cam:([\w-]{3,40})\]\]\s*(.*)$/;

const INLINE_RE = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|(?<!\*)\*([^*\s][^*\n]*?)\*(?!\*)|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?"'\]])/g;

export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  let last = 0;
  for (const m of text.matchAll(INLINE_RE)) {
    const idx = m.index ?? 0;
    if (idx > last) out.push({ kind: "text", text: text.slice(last, idx) });
    if (m[1] !== undefined) out.push({ kind: "code", text: m[1] });
    else if (m[2] !== undefined) out.push({ kind: "bold", text: m[2] });
    else if (m[3] !== undefined) out.push({ kind: "italic", text: m[3] });
    else if (m[4] !== undefined && m[5] !== undefined) out.push({ kind: "link", text: m[4], url: m[5] });
    else if (m[6] !== undefined) out.push({ kind: "link", text: m[6], url: m[6] });
    last = idx + m[0].length;
  }
  if (last < text.length) out.push({ kind: "text", text: text.slice(last) });
  return out.length ? out : [{ kind: "text", text }];
}

export function parseBlocks(raw: string): Block[] {
  const text = raw.replace(/\r\n/g, "\n").trim();
  if (!text) return [];
  const lines = text.split("\n");
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }
    const cam = line.match(CAM_LINE);
    if (cam) {
      blocks.push({ kind: "cam", id: cam[1], caption: cam[2].trim() });
      i++;
      continue;
    }
    const fence = line.match(/^```([a-zA-Z0-9_+-]*)\s*$/);
    if (fence) {
      const lang = fence[1] || "";
      const buf: string[] = [];
      i++;
      while (i < lines.length && !/^```\s*$/.test(lines[i])) {
        buf.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push({ kind: "code", lang, code: buf.join("\n") });
      continue;
    }
    const head = line.match(/^(#{1,3})\s+(.+)$/);
    if (head) {
      blocks.push({ kind: "heading", level: head[1].length as 1 | 2 | 3, inlines: parseInline(head[2].trim()) });
      i++;
      continue;
    }
    if (/^>\s?/.test(line)) {
      const q: string[] = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) {
        q.push(lines[i].replace(/^>\s?/, ""));
        i++;
      }
      blocks.push({ kind: "quote", inlines: parseInline(q.join("\n")) });
      continue;
    }
    const ul = CAM_LINE.test(line) ? null : line.match(/^\s*[-*•]\s+(.+)$/);
    const ol = line.match(/^\s*\d+[.)]\s+(.+)$/);
    if (ul || ol) {
      const ordered = !!ol;
      const items: Inline[][] = [];
      const re = ordered ? /^\s*\d+[.)]\s+(.+)$/ : /^\s*[-*•]\s+(.+)$/;
      while (i < lines.length) {
        const m = lines[i].match(re);
        if (!m) break;
        items.push(parseInline(m[1]));
        i++;
      }
      blocks.push({ kind: "list", ordered, items });
      continue;
    }
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^```/.test(lines[i]) &&
      !CAM_LINE.test(lines[i]) &&
      !/^#{1,3}\s+/.test(lines[i]) &&
      !/^>\s?/.test(lines[i]) &&
      !/^\s*[-*•]\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i])
    ) {
      para.push(lines[i]);
      i++;
    }
    blocks.push({ kind: "paragraph", inlines: parseInline(para.join("\n")) });
  }
  return blocks;
}

/** Подпись разделителя даты в ленте сообщений: «Сегодня», «Вчера» или «15 ноября». */
export function dayLabel(ts: number, nowMs = Date.now()): string {
  const d = new Date(ts * 1000);
  const now = new Date(nowMs);
  const dayStart = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((dayStart(now) - dayStart(d)) / 86_400_000);
  if (diff === 0) return "Сегодня";
  if (diff === 1) return "Вчера";
  return d.toLocaleDateString("ru-RU", { day: "numeric", month: "long", ...(d.getFullYear() !== now.getFullYear() ? { year: "numeric" } : {}) });
}
