/**
 * Телевизор: пульт вместо пальца. WebView на Android TV не водит фокус стрелками между кнопками сам —
 * делаем это здесь: стрелка переводит фокус на ближайший элемент в ту сторону, OK (Enter) нажимает его.
 * В поле ввода стрелки влево/вправо двигают курсор, пока он не упрётся в край.
 */

import { topModal } from "./back";

type Dir = "left" | "right" | "up" | "down";
const KEYS: Record<string, Dir> = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down" };
const FOCUSABLE =
  'button:not([disabled]), a[href], input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export interface Box { left: number; top: number; right: number; bottom: number }

export function isTv(): boolean {
  const bridge = (globalThis as { JarvisScreen?: { isTv?: () => boolean } }).JarvisScreen;
  try {
    if (bridge?.isTv?.()) return true;
  } catch {
    /* мост есть только в приложении Android */
  }
  return typeof navigator !== "undefined" && /\b(Android TV|AFT\w+|BRAVIA|MiTV|SmartTV|GoogleTV)\b/i.test(navigator.userAgent);
}

/** Насколько кандидат подходит как «следующий в сторону dir»: меньше — лучше, null — не в ту сторону. */
export function score(from: Box, to: Box, dir: Dir): number | null {
  const fx = (from.left + from.right) / 2, fy = (from.top + from.bottom) / 2;
  const tx = (to.left + to.right) / 2, ty = (to.top + to.bottom) / 2;
  let main: number, side: number;
  if (dir === "left" || dir === "right") {
    main = dir === "right" ? to.left - from.right : from.left - to.right;
    if ((dir === "right" ? tx - fx : fx - tx) <= 1) return null;
    // перекрываются по вертикали — тот же ряд, сбоку штрафа нет
    side = to.bottom > from.top && to.top < from.bottom ? 0 : Math.abs(ty - fy);
  } else {
    main = dir === "down" ? to.top - from.bottom : from.top - to.bottom;
    if ((dir === "down" ? ty - fy : fy - ty) <= 1) return null;
    side = to.right > from.left && to.left < from.right ? 0 : Math.abs(tx - fx);
  }
  return Math.max(0, main) + side * 2;
}

export function pick(from: Box, boxes: Box[], dir: Dir): number {
  let best = -1, bestScore = Infinity;
  boxes.forEach((b, i) => {
    const s = score(from, b, dir);
    if (s !== null && s < bestScore) [best, bestScore] = [i, s];
  });
  return best;
}

function visible(el: HTMLElement): boolean {
  const r = el.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return false;
  const st = getComputedStyle(el);
  return st.visibility !== "hidden" && st.display !== "none" && !el.closest("[inert], [aria-hidden='true']");
}

function caretCanMove(el: Element, dir: Dir): boolean {
  if (!(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement)) return false;
  if (el instanceof HTMLInputElement && el.type === "range") return dir === "left" || dir === "right";
  if (el instanceof HTMLTextAreaElement && (dir === "up" || dir === "down")) {
    // вверх-вниз по строкам — только внутри многострочного текста; с первой или последней строки — уходим
    const at = el.selectionStart ?? 0;
    return dir === "up" ? el.value.lastIndexOf("\n", at - 1) >= 0 : el.value.indexOf("\n", at) >= 0;
  }
  if (dir !== "left" && dir !== "right") return false;
  try {
    const at = el.selectionStart ?? 0;
    return dir === "left" ? at > 0 : at < el.value.length;
  } catch {
    return false;      // у checkbox и подобных курсора нет
  }
}

export function startTvNav(root: HTMLElement = document.documentElement): () => void {
  root.classList.add("tv");
  const onKey = (e: KeyboardEvent) => {
    const dir = KEYS[e.key];
    if (!dir || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
    const cur = document.activeElement as HTMLElement | null;
    if (cur && cur !== document.body && caretCanMove(cur, dir)) return;
    // открыто окно поверх (камера, плеер, меню трека) — стрелки ходят только внутри него
    const scope: ParentNode = topModal() ?? document;
    const all = [...scope.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => el !== cur && visible(el));
    if (!all.length) return;
    e.preventDefault();
    if (!cur || cur === document.body || (scope !== document && !(scope as HTMLElement).contains(cur))) {
      all[0].focus();
      return;
    }
    const i = pick(cur.getBoundingClientRect(), all.map((el) => el.getBoundingClientRect()), dir);
    if (i >= 0) {
      all[i].focus({ preventScroll: true });
      all[i].scrollIntoView({ block: "nearest", inline: "nearest", behavior: "smooth" });
    } else if (dir === "up" || dir === "down") {
      // дальше кнопок нет — просто листаем, что под фокусом
      (cur.closest(".scroll") ?? document.scrollingElement)?.scrollBy({ top: dir === "down" ? 200 : -200, behavior: "smooth" });
    }
  };
  window.addEventListener("keydown", onKey, true);
  // окно открылось — фокус сразу на его кнопки, а не на то, что осталось под ним
  const watchModals = new MutationObserver(() => {
    const modal = topModal();
    const cur = document.activeElement;
    if (modal && !(cur && modal.contains(cur))) {
      const first = [...modal.querySelectorAll<HTMLElement>(FOCUSABLE)].find(visible);
      first?.focus({ preventScroll: true });
    }
  });
  watchModals.observe(document.body, { childList: true, subtree: true });
  // первая кнопка в фокусе сразу — иначе пульт «не работает», пока не нажмёшь стрелку
  setTimeout(() => {
    if (document.activeElement === document.body) document.querySelector<HTMLElement>(FOCUSABLE)?.focus();
  }, 800);
  return () => {
    watchModals.disconnect();
    window.removeEventListener("keydown", onKey, true);
    root.classList.remove("tv");
  };
}
