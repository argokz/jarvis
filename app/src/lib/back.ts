/**
 * Кнопка «Назад» (пульт ТВ, телефон): закрыть то, что открыто поверх, — окно камеры, запись, плеер,
 * меню трека; если открытого нет — вернуться в «Чат»; если и так в «Чате» — false, и приложение
 * выходит. Android спрашивает window.__jarvisBack() (MainActivity), браузер и ПК — клавиша Escape.
 */
const CLOSERS = '[aria-label^="Закрыть"], [aria-label="Свернуть"], [aria-label="Назад"], .close';

/** Верхнее открытое окно: последнее видимое [aria-modal="true"]. */
export function topModal(doc: Document = document): HTMLElement | null {
  const all = [...doc.querySelectorAll<HTMLElement>('[aria-modal="true"]')].filter((el) => el.getClientRects().length > 0);
  return all[all.length - 1] ?? null;
}

export function goBack(opts: { tab: () => string; home: () => void }, doc: Document = document): boolean {
  const modal = topModal(doc);
  if (modal) {
    const close = modal.querySelector<HTMLElement>(CLOSERS);
    if (close) close.click();
    else modal.click();          // окно закрывается нажатием на тёмный фон (@click.self)
    return true;
  }
  const menus = [...doc.querySelectorAll<HTMLElement>('[role="menu"]')].filter((el) => el.getClientRects().length > 0);
  const menu = menus[menus.length - 1];
  if (menu) {
    // меню «Ещё» закрывается своей клавишей Escape
    menu.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    return true;
  }
  if (opts.tab() !== "chat") {
    opts.home();
    return true;
  }
  return false;
}
