/**
 * Название, комната и имена для голоса в карточке устройства: проверка до отправки и «что изменилось».
 * Пределы — те же, что у ядра (homepanel.update), чтобы не гонять запрос ради отказа.
 */
import type { HomeItem } from "./api";

export const NAME_LEN = 80;
export const ROOM_LEN = 40;
export const ALIAS_LEN = 60;
export const ALIAS_MAX = 10;
export const NEW_ROOM = "__new__"; // пункт «Новая комната…» в списке комнат

/** Как сохранит ядро: пробелы по краям убраны, подряд идущие — один. */
export const tidy = (text: string): string => text.replace(/\s+/g, " ").trim();

const same = (a: string, b: string): boolean => tidy(a).toLocaleLowerCase("ru") === tidy(b).toLocaleLowerCase("ru");

type Named = Pick<HomeItem, "name" | "aliases">;
type Placed = Pick<HomeItem, "entity_id" | "name" | "aliases" | "area_id" | "exposed">;

/**
 * Какое другое устройство ассистента в комнате area уже зовут одним из names; "" — никакое.
 * В разных комнатах одинаковые имена — норма (голос различает по комнате), в одной — «какой из торшеров?».
 * То же правило проверяет ядро (homepanel._clash); здесь — чтобы сказать до отправки.
 */
export function takenBy(names: string[], area: string, self: string, items: Placed[]): string {
  const wanted = names.map(tidy).filter(Boolean);
  if (!wanted.length) return "";
  for (const other of items) {
    if (other.entity_id === self || !other.exposed || (other.area_id ?? "") !== area) continue;
    if ([other.name, ...(other.aliases ?? [])].some((n) => wanted.some((w) => same(w, n)))) return other.name;
  }
  return "";
}

const taken = (name: string, other: string, area: string) =>
  `«${tidy(name)}» — так уже зовут «${other}» ${area ? "в этой комнате" : "среди устройств без комнаты"}: голос не поймёт, какое включать.`;

/** Почему это имя для голоса не добавить; пустая строка — можно. Пустой ввод — не ошибка, кнопка просто неактивна. */
export function aliasProblem(input: string, item: Named & Partial<Placed>, items: Placed[] = []): string {
  const alias = tidy(input);
  const list = item.aliases ?? [];
  if (list.length >= ALIAS_MAX) return `Имён для голоса уже ${ALIAS_MAX} — больше нельзя. Уберите лишнее.`;
  if (!alias) return "";
  if (alias.length > ALIAS_LEN) return `Не длиннее ${ALIAS_LEN} знаков.`;
  if (same(alias, item.name)) return "Так устройство уже называется — второе такое имя не нужно.";
  const twin = list.find((a) => same(a, alias));
  if (twin) return `Имя «${twin}» уже есть.`;
  const other = takenBy([alias], item.area_id ?? "", item.entity_id ?? "", items);
  if (other) return taken(alias, other, item.area_id ?? "");
  return "";
}

export interface SettingsForm {
  name: string;
  room: string; // id комнаты, "" — без комнаты, NEW_ROOM — новая
  newRoom: string;
}
export interface SettingsPatch {
  name?: string;
  area_id?: string;
  new_area?: string;
}

/**
 * Что отправить ядру по форме «Название и комната». patch пустой — менять нечего (кнопка неактивна);
 * error — почему так не сохранить; hint — что произойдёт, если это неочевидно.
 */
export function settingsPatch(
  item: Pick<HomeItem, "name" | "area_id" | "renamed"> & Partial<Placed>,
  form: SettingsForm,
  rooms: { id: string; name: string }[],
  items: Placed[] = [],
): { patch: SettingsPatch; error: string; hint: string } {
  const patch: SettingsPatch = {};
  let error = "";
  let hint = "";
  const name = tidy(form.name);
  if (name.length > NAME_LEN) error = `Название — не длиннее ${NAME_LEN} знаков.`;
  else if (!name) {
    if (item.renamed) {
      patch.name = ""; // ядро вернёт название производителя
      hint = "Пустое название — вернётся название от производителя.";
    } else error = "Впишите название.";
  } else if (name !== tidy(item.name)) patch.name = name; // лишние пробелы в имени производителя — не правка

  const current = item.area_id ?? "";
  if (form.room === NEW_ROOM) {
    const room = tidy(form.newRoom);
    const known = rooms.find((r) => same(r.name, room));
    if (!room) error ||= "Впишите название новой комнаты.";
    else if (room.length > ROOM_LEN) error ||= `Комната — не длиннее ${ROOM_LEN} знаков.`;
    else if (known) {
      // такая комната уже есть — переносим в неё, а не плодим вторую с тем же именем
      if (known.id !== current) patch.area_id = known.id;
      hint ||= known.id === current ? "Устройство уже в этой комнате." : `Комната «${known.name}» уже есть — устройство будет в ней.`;
    } else patch.new_area = room;
  } else if (form.room !== current) patch.area_id = form.room;
  if (!error && !patch.new_area) {
    // в новой комнате важны все имена устройства, в прежней — только новое название
    const area = patch.area_id ?? current;
    const names = area !== current ? [patch.name || item.name, ...(item.aliases ?? [])] : patch.name ? [patch.name] : [];
    const clash = names.find((n) => takenBy([n], area, item.entity_id ?? "", items));
    if (clash) error = taken(clash, takenBy([clash], area, item.entity_id ?? "", items), area);
  }
  return { patch, error, hint };
}

/** Отказ ядра по-человечески: «имён для голоса — не больше десяти» → с заглавной и точкой. */
export function readable(error: string): string {
  const text = error.trim();
  if (!text) return "";
  const capital = text[0].toLocaleUpperCase("ru") + text.slice(1);
  return /[.!?…»)]$/.test(capital) ? capital : `${capital}.`;
}
