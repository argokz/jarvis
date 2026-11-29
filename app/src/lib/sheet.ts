/**
 * Карточки поверх приложения (проект, запуск): фокус уходит в карточку и возвращается туда, откуда её
 * открыли; Tab не выходит за карточку; Esc закрывает только верхнюю и не выбрасывает недописанный текст.
 */
import { nextTick, onBeforeUnmount, onMounted, type Ref } from "vue";

/**
 * Куда перевести фокус по Tab внутри карточки: с последнего элемента — на первый, с первого по Shift+Tab —
 * на последний; фокус вне элементов карточки (на самой карточке) — на край. -1 — пусть браузер решит сам.
 */
export function wrapFocus(count: number, current: number, back: boolean): number {
  if (count === 0) return -1;
  if (current < 0) return back ? count - 1 : 0;
  if (back && current === 0) return count - 1;
  if (!back && current === count - 1) return 0;
  return -1;
}

/** Esc закрывает карточку, если она верхняя и в ней нет недописанного текста (его жалко терять). */
export const escCloses = (top: boolean, drafts: string[]): boolean => top && drafts.every((d) => !d.trim());

/**
 * После действия в карточке фокус не должен упасть на страницу: нажатая кнопка стала неактивной
 * («Сохранить» — менять больше нечего) или исчезла (✕ у убранного имени). Тогда — на fallback или на карточку.
 */
export function keepFocus(sheet: HTMLElement | undefined, fallback?: HTMLElement | null): void {
  if (!sheet) return;
  const active = document.activeElement as HTMLElement | null;
  const lost = !active || active === document.body || !active.isConnected || (active as HTMLButtonElement).disabled === true;
  if (!lost) return;
  const usable = fallback && fallback.isConnected && !(fallback as HTMLInputElement).disabled && sheet.contains(fallback);
  (usable ? fallback : sheet).focus();
}

const FOCUSABLE ='a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

export interface SheetOptions {
  close: () => void;
  top: () => boolean; // карточка верхняя: над ней не открыта другая
  drafts?: () => string[]; // недописанные поля: пока они не пусты, Esc не закрывает
}

/** Фокус, Tab и Esc для карточки. el — сама карточка (role=dialog, tabindex=-1). */
export function useSheet(el: Ref<HTMLElement | undefined>, o: SheetOptions): void {
  let opener: Element | null = null;

  function onKey(e: KeyboardEvent) {
    if (!o.top() || e.defaultPrevented) return;
    if (e.key === "Escape") {
      if (escCloses(true, o.drafts?.() ?? [])) {
        e.preventDefault();
        o.close();
      }
      return;
    }
    if (e.key !== "Tab" || !el.value) return;
    const items = [...el.value.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((x) => x.offsetParent !== null || x === document.activeElement);
    const next = wrapFocus(items.length, items.indexOf(document.activeElement as HTMLElement), e.shiftKey);
    if (next >= 0) {
      e.preventDefault();
      items[next].focus();
    } else if (!el.value.contains(document.activeElement)) {
      e.preventDefault();
      el.value.focus();
    }
  }

  onMounted(() => {
    opener = document.activeElement;
    el.value?.focus();
    document.addEventListener("keydown", onKey);
  });
  onBeforeUnmount(() => {
    document.removeEventListener("keydown", onKey);
    const back = opener;
    // после того как Vue снимет inert с карточки под нами — иначе фокус туда не встанет
    void nextTick(() => {
      if (back instanceof HTMLElement && back.isConnected && back !== document.body) return back.focus();
      // кнопки, которой открыли, уже нет (например, «Запустить» сменилась) — на карточку под нами
      const below = [...document.querySelectorAll<HTMLElement>('[role="dialog"]')].pop();
      below?.focus();
    });
  });
}
