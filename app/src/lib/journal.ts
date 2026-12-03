/**
 * Запись журнала по-человечески: «Ёлка — выключить», «Таймер на 3 секунды», «Музыка: спокойная музыка» —
 * вместо сырого JSON вызова инструмента. Неизвестный инструмент показывается парами «поле: значение».
 */
import type { JournalEvent } from "./api";
import { stateLabel } from "./code";
import { shortPath } from "./format";

export interface Entry {
  icon: string;
  title: string;
  detail: string; // что именно: устройство, запрос, файл
  area: "home" | "agent" | "code" | "pc" | "time" | "access" | "web" | "other"; // для фильтра ленты
  bad?: boolean; // отказ или ошибка
}

const ACTION: Record<string, string> = {
  on: "включить", off: "выключить", toggle: "переключить", play_pause: "пауза или продолжить",
};
const LEVEL: Record<string, [string, string]> = {
  brightness: ["яркость", "%"], volume: ["громкость", "%"], position: ["положение", "%"], temperature: ["температура", "°"],
};
const KIND: Record<string, string> = { timer: "Таймер", alarm: "Будильник", reminder: "Напоминание" };
const MEDIA: Record<string, string> = {
  play: "играть", pause: "пауза", toggle: "пауза или продолжить", next: "следующий трек", previous: "предыдущий трек", stop: "стоп",
};
const ROLE: Record<string, string> = { resident: "жилец", simple: "простой" };
const SKIP = new Set(["flow_id", "fields", "output_mode", "maxResults", "-n", "-i"]);

function parse(text: string): Record<string, unknown> {
  try {
    const value = JSON.parse(text || "null");
    return value && typeof value === "object" && !Array.isArray(value) ? value : { text: String(value ?? "") };
  } catch {
    return salvage(text) ?? { text };
  }
}

/**
 * Ядро режет запись журнала до 300 знаков прямо по JSON — объект остаётся незакрытым. Достаём целые
 * поля «ключ: значение» верхнего уровня, а обрезанную строку в конце — с «…». Не объект — null.
 */
export function salvage(text: string): Record<string, unknown> | null {
  if (!text.startsWith("{")) return null;
  const out: Record<string, unknown> = {};
  const field = /"([^"\\]+)"\s*:\s*(?:"((?:[^"\\]|\\.)*)("|\\?$)|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?=\s*[,}])|(true|false|null)(?=\s*[,}]))\s*,?\s*/y;
  field.lastIndex = 1;
  for (let m = field.exec(text); m; m = field.exec(text)) {
    const [, key, str, closed, num, lit] = m;
    if (str !== undefined) {
      let value: string;
      try {
        value = JSON.parse(`"${str.replace(/\\u[0-9a-fA-F]{0,3}$/, "")}"`); // \u, оборванный на середине
      } catch {
        value = str;
      }
      out[key] = closed === '"' ? value : value + "…";
    } else if (num !== undefined) out[key] = Number(num);
    else out[key] = JSON.parse(lit);
    if (closed !== undefined && closed !== '"') break; // строка оборвалась — дальше ничего нет
  }
  return Object.keys(out).length ? out : null;
}

const str = (v: unknown, limit = 120): string => {
  const s = typeof v === "string" ? v : v === undefined || v === null ? "" : JSON.stringify(v);
  return s.length > limit ? s.slice(0, limit - 1) + "…" : s;
};

/** Поля, которые остались непонятными, — «поле: значение», без скобок и кавычек JSON. */
function pairs(p: Record<string, unknown>): string {
  return Object.entries(p)
    .filter(([k, v]) => !SKIP.has(k) && v !== null && v !== "" && !(Array.isArray(v) && !v.length))
    .map(([k, v]) => (Object.keys(p).length === 1 ? str(v) : `${k}: ${str(v, 60)}`))
    .join(" · ");
}

/** Камера по id: pc, dev-…, ipc-… → понятное название. */
const camName = (v: unknown): string => {
  const id = String(v ?? "");
  return id === "pc" ? "Вебкамера ПК" : id.startsWith("dev-") ? "Камера устройства" : id.startsWith("ip") ? "IP-камера" : id;
};

/** Имя инструмента без служебных приставок: mcp__home__intent__HassTurnOn → HassTurnOn. */
export const bareTool = (name: string): string => name.replace(/^mcp__[a-z]+__/, "").replace(/^(intent|homeassistant|todo)__/, "");

/** Файл репозитория (не заметка vault): путь как есть, длинный — последние части. */
const repoPath = (v: unknown): string => {
  const s = str(v, 300);
  const parts = s.split("/").filter(Boolean);
  return parts.length > 3 ? "…/" + parts.slice(-3).join("/") : s;
};

/** Записи запусков Claude Code: состояние запуска, его правки и команды, отказы. */
function code(kind: string, tool: string, p: Record<string, unknown>): Entry {
  if (kind === "code_run") {
    const cost = typeof p.cost_usd === "number" ? `, $${p.cost_usd.toFixed(2)}` : "";
    return { icon: "🧑‍💻", title: `Запуск в ${str(p.project) || "проекте"}: ${stateLabel(tool)}${cost}`, detail: str(p.task, 160), area: "code",
      bad: tool === "failed" || tool === "blocked" };
  }
  if (kind === "code_denied") {
    return { icon: "⛔", title: `Отказано: ${tool}`, detail: [str(p.target, 160), str(p.reason, 200)].filter(Boolean).join(" — "), area: "code", bad: true };
  }
  const summary = p.summary ?? p.text;
  if (tool === "Edit" || tool === "Write") return { icon: "✏️", title: `Правка ${repoPath(summary)}`, detail: "", area: "code" };
  if (tool === "Bash") return { icon: "⌨️", title: `Команда: ${str(summary, 160)}`, detail: "", area: "code" };
  if (tool === "Read") return { icon: "📖", title: `Чтение ${repoPath(summary)}`, detail: "", area: "code" };
  if (tool === "Grep" || tool === "Glob") return { icon: "🔍", title: `Поиск: ${str(summary)}`, detail: "", area: "code" };
  return { icon: "🧑‍💻", title: tool || "Claude Code", detail: str(summary, 160), area: "code" };
}

export function describe(j: Pick<JournalEvent, "kind" | "name" | "text">, deviceName: (id: string) => string = (id) => id): Entry {
  const p = parse(j.text);
  const tool = bareTool(j.name || "");
  const by = typeof p.by === "string" && p.by !== "владелец" ? ` (${p.by})` : "";

  // расход на камеры: утренняя сводка и узнавание по фото (дешёвая модель)
  if ((j.kind === "summary" || j.kind === "identify") && !j.name) {
    const cost = typeof p.cost_usd === "number" ? `$${p.cost_usd.toFixed(4)}` : "";
    return { icon: "📹", title: j.kind === "summary" ? "Сводка по камерам" : "Узнал, кто на камере", detail: cost, area: "home" };
  }

  if (j.kind === "alert") {
    if (j.name.startsWith("webhook:") || j.name.startsWith("rule:")) {
      const prio = Number(p.priority ?? 4);
      const isRule = j.name.startsWith("rule:");
      return {
        icon: prio >= 5 ? "🚨" : isRule ? "🚪" : "📡",
        title: str(p.message) || `Событие дома: ${j.name.split(":")[1] ?? ""}`,
        detail: p.scenario ? `сценарий: ${str(p.scenario)}` : isRule ? "сторож дома" : "вебхук Home Assistant",
        area: "home",
        bad: prio >= 5,
      };
    }
    return { icon: { timer: "⏱️", alarm: "⏰", reminder: "📌" }[j.name] ?? "🔔", title: str(p.text) || KIND[j.name] || "Сработало", detail: "", area: "time" };
  }
  if (j.kind === "code_run" || j.kind === "code_tool" || j.kind === "code_denied") return code(j.kind, tool, p);
  if (j.kind === "denied") return { icon: "⛔", title: `Не разрешено: ${tool}`, detail: str(p.reason ?? p.text), area: "agent", bad: true };
  if (j.kind === "error") return { icon: "❗", title: "Ошибка", detail: str(p.text ?? j.text, 200), area: "other", bad: true };
  if (j.kind === "confirm_asked") return { icon: "❓", title: "Запрос подтверждения", detail: j.name, area: "agent" };
  if (j.kind === "confirm_resolved") {
    return { icon: p.approved ? "✔️" : "✖️", title: p.approved ? "Подтверждено" : "Отклонено", detail: j.name, area: "agent" };
  }

  const device = (key = "entity_id") => deviceName(String(p[key] ?? ""));
  switch (tool) {
    case "home_panel": {
      const action = String(p.action ?? "");
      const level = LEVEL[action];
      const what = level ? `${level[0]} ${p.value}${level[1]}` : ACTION[action] ?? action;
      return { icon: "🏠", title: `${device()} — ${what}`, detail: `с вкладки «Дом»${by}`, area: "home" };
    }
    case "home_say":
      return { icon: "🔊", title: `Сказать на колонке: «${str(p.text, 80)}»`, detail: device() + by, area: "home" };
    case "home_broadcast":
      return { icon: "📢", title: `Объявление дома: «${str(p.text, 80)}»`, detail: by.trim(), area: "home" };
    case "home_undo":
      return { icon: "↩️", title: `Отмена команды: ${str(p.name)}`, detail: by.trim(), area: "home" };
    case "home_remote":
      return { icon: "📺", title: `${device()} — кнопка ${str(p.command)}`, detail: `пульт ТВ${by}`, area: "home" };
    case "home_tv_app":
      return { icon: "📺", title: `${device()} — открыть «${str(p.app, 80)}»`, detail: `на телевизоре${by}`, area: "home" };
    case "tv_control":
      return { icon: "📺", title: `Телевизор — ${str(p.app ?? p.query ?? p.key ?? p.action)}`, detail: "", area: "home" };
    case "home_settings": {
      const parts = [p.name !== undefined && `название «${p.name}»`, (p.area_id !== undefined || p.new_area) && "комната",
        p.aliases && `имена: ${(p.aliases as string[]).join(", ") || "нет"}`].filter(Boolean);
      return { icon: "✏️", title: `Изменено устройство: ${device()}`, detail: parts.join(", "), area: "home" };
    }
    case "home_expose":
      return { icon: "🎙", title: `${device()} — ${p.exposed ? "открыто" : "закрыто"} для голоса`, detail: "", area: "home" };
    case "home_add_device":
      return { icon: "➕", title: "Добавление устройства", detail: "шаг мастера Home Assistant", area: "home" };
    case "HassTurnOn":
    case "HassTurnOff":
      return { icon: "🏠", title: `${str(p.name ?? p.area ?? p.domain ?? "устройство")} — ${tool === "HassTurnOn" ? "включить" : "выключить"}`,
        detail: [p.area && `комната: ${p.area}`, "голосом или в чате"].filter(Boolean).join(" · "), area: "home" };
    case "HassLightSet":
      return { icon: "💡", title: `${str(p.name ?? p.area ?? "свет")} — ${p.brightness !== undefined ? `яркость ${p.brightness}%` : "свет"}`,
        detail: pairs(Object.fromEntries(Object.entries(p).filter(([k]) => !["name", "brightness"].includes(k)))), area: "home" };
    case "GetLiveContext":
      return { icon: "👀", title: "Посмотрел состояние дома", detail: "", area: "home" };
    case "get_items":
      return { icon: "📝", title: `Список: ${str(p.todo_list ?? "")}`, detail: "", area: "home" };
    case "music_play":
      return { icon: "🎵", title: `Музыка: ${str(p.query ?? p.action ?? "")}`, detail: p.where === "station" ? "на Станции" : "", area: "pc" };
    case "pc_media":
      return { icon: "⏯", title: `Плеер — ${MEDIA[String(p.action)] ?? str(p.action)}`, detail: "", area: "pc" };
    case "pc_volume":
      return { icon: "🔉", title: `Громкость — ${{ up: "громче", down: "тише", set: "на", mute: "выключить звук", unmute: "включить звук" }[String(p.action)] ?? str(p.action)}${p.value !== undefined && p.value !== null ? ` ${p.value}` : ""}`, detail: "", area: "pc" };
    case "pc_youtube":
      return { icon: "▶️", title: `YouTube: ${str(p.query)}`, detail: "", area: "pc" };
    case "pc_open_url":
      return { icon: "🌐", title: "Открыть сайт", detail: str(p.url), area: "pc" };
    case "pc_notify":
      return { icon: "💬", title: `Уведомление: ${str(p.text)}`, detail: "", area: "pc" };
    case "pc_audio_output":
      return { icon: "🎧", title: `Аудиовыход переключён (${str(p.sink_id)})`, detail: "", area: "pc" };
    case "pc_power":
      return { icon: "🔒", title: p.action === "suspend" ? "Компьютер переведён в сон" : "Экран компьютера заблокирован", detail: "", area: "pc" };
    case "pc_browser_tabs":
      return {
        icon: "🌐",
        title: `Вкладки браузера: ${{ list: "список", open: "открыть", close: "закрыть", activate: "переключить", reload: "обновить" }[String(p.action)] ?? str(p.action)}`,
        detail: str(p.url ?? p.query ?? p.tab_id ?? ""),
        area: "pc",
      };
    case "pc_apps":
      return {
        icon: "🖥️",
        title: `Приложения ПК: ${{ running: "запущенные", installed: "установленные", launch: "запуск", close: "закрытие" }[String(p.action)] ?? str(p.action)}`,
        detail: str(p.query ?? ""),
        area: "pc",
      };
    case "pc_services":
      return {
        icon: "⚙️",
        title: `Служба ${str(p.unit || "systemd")}: ${str(p.action)}`,
        detail: "",
        area: "pc",
      };
    case "pc_terminal_search":
      return {
        icon: "⌨️",
        title: `Поиск в терминале (${str(p.kind)})`,
        detail: str(p.query ?? ""),
        area: "pc",
      };
    case "mode_set":
      return { icon: "🎛️", title: `Режим работы: ${{ normal: "Обычный", focus: "Работаю", guests: "Гости", night: "Ночь" }[String(p.mode)] ?? str(p.mode)}`, detail: "", area: "agent" };
    case "memory_digest":
      return { icon: "📝", title: "Записаны итоги дня в журнал", detail: str(p.file), area: "agent" };
    case "print_file":
      return { icon: "🖨", title: "Печать", detail: shortPath(str(p.path ?? p.file, 300)), area: "pc" };
    case "screen_look":
      return { icon: "🖥", title: "Посмотрел на экран", detail: "", area: "pc" };
    case "schedule_set": {
      const when = p.at ? `на ${String(p.at).replace(/^\d{4}-\d{2}-\d{2} /, "")}` : p.in_seconds ? `через ${Math.round(Number(p.in_seconds) / 60) || 1} мин` : "";
      return { icon: "⏰", title: `${KIND[String(p.kind)] ?? "Запись"} ${when}`.trim(), detail: str(p.text ?? p.repeat ?? ""), area: "time" };
    }
    case "schedule_cancel":
      return { icon: "🗑", title: `Отменить: ${p.all ? "все" : ""} ${KIND[String(p.kind)]?.toLowerCase() ?? ""}${p.id ? ` №${p.id}` : ""}`.replace(/\s+/g, " ").trim(), detail: "", area: "time" };
    case "schedule_list":
      return { icon: "📋", title: "Посмотрел, что запланировано", detail: "", area: "time" };
    case "schedule_dismiss":
      return { icon: "🔕", title: "Выключил звонок", detail: "", area: "time" };
    case "scenario_run":
      return { icon: "✨", title: `Сценарий: ${str(p.name)}`, detail: by.trim(), area: "home" };
    case "scenario_list":
      return { icon: "📋", title: "Посмотрел сценарии", detail: "", area: "home" };
    case "scenario_save":
      return { icon: "✨", title: `Сохранён сценарий: ${str(p.name)}`, detail: Array.isArray(p.phrases) ? (p.phrases as string[]).map((x) => `«${x}»`).join(", ") : "", area: "home" };
    case "scenario_delete":
      return { icon: "🗑", title: `Удалён сценарий: ${str(p.name)}`, detail: "", area: "home" };
    case "vault_search":
      return { icon: "🔎", title: `Поиск в заметках: «${str(p.query, 80)}»`, detail: p.folder ? `папка: ${str(p.folder)}` : "", area: "agent" };
    case "camera_watch":
      return { icon: "📹", title: "Смотрели камеру", detail: camName(p.source), area: "home" };
    case "camera_pc":
      return { icon: "📹", title: `Вебкамера ПК — ${p.allow ? "разрешено смотреть" : "запрещено смотреть"}`, detail: "", area: "home" };
    case "camera_record":
      return { icon: "⏺", title: `${camName(p.source)} — ${p.on ? "запись включена" : "запись выключена"}`, detail: "", area: "home" };
    case "camera_ip_save":
      return { icon: "📹", title: `IP-камера: ${str(p.name)}`, detail: str(p.host), area: "home" };
    case "camera_ip_remove":
      return { icon: "📹", title: "Убрана IP-камера", detail: "", area: "home" };
    case "camera_control": {
      const what: Record<string, string> = { infrared: "ночная подсветка", flip: "переворот", mirror: "отражение",
        brightness: "яркость", reboot: "перезагрузка", audio: "микрофон камеры", preset_goto: "к позиции", preset_set: "запомнить позицию" };
      return { icon: "🎛", title: `Камера — ${what[String(p.key)] ?? str(p.key)}`, detail: p.value !== undefined && p.value !== null ? str(p.value) : "", area: "home" };
    }
    case "intercom_call":
      return { icon: "🗣", title: "Разговор с устройством", detail: "", area: "home" };
    case "people_add":
      return { icon: "👤", title: "Добавлен в «Кого узнавать»", detail: ({ person: "человек", cat: "кошка", dog: "собака" } as Record<string, string>)[String(p.kind)] ?? "", area: "home" };
    case "people_remove":
      return { icon: "👤", title: "Убран из «Кого узнавать»", detail: "", area: "home" };
    case "camera":
      return { icon: "📹", title: `Камера: ${str(p.action)}`, detail: str(p.camera ?? ""), area: "home" };
    case "camera_look":
    case "camera_event_look":
      return { icon: "👀", title: "Посмотрел камеру", detail: str(p.camera ?? p.ids ?? ""), area: "home" };
    case "camera_events":
      return { icon: "📹", title: "Посмотрел события камер", detail: p.hours ? `за ${p.hours} ч` : "", area: "home" };
    case "access_invite":
      return { icon: "🔑", title: `Выдан код: ${str(p.name)}`, detail: ROLE[String(p.role)] ?? "", area: "access" };
    case "access_redeem":
      return { icon: "🔑", title: `Вошёл по коду: ${str(p.name)}`, detail: ROLE[String(p.role)] ?? "", area: "access" };
    case "access_revoke":
      return { icon: "🚫", title: `Забран доступ: ${str(p.name)}`, detail: ROLE[String(p.role)] ?? "", area: "access" };
    case "settings_save":
      return { icon: "⚙️", title: "Изменены настройки", detail: Array.isArray(p.changed) ? (p.changed as string[]).join(", ") : "", area: "access" };
    case "core_restart":
      return { icon: "🔄", title: "Перезапуск ядра", detail: "", area: "access" };
    case "delegate":
      return { icon: "🧠", title: "Передал агенту", detail: str(p.task, 160), area: "agent" };
    case "browser_task":
      return { icon: "🌐", title: "Поручение браузеру", detail: str(p.task, 160), area: "web" };
    case "project_registry":
      return { icon: "📁", title: "Посмотрел проекты", detail: p.filter ? `фильтр: ${p.filter}` : "", area: "agent" };
    case "find_files":
      return { icon: "🔍", title: `Поиск файлов: ${str(p.query)}`, detail: "", area: "pc" };
    case "open_file":
      return { icon: "📂", title: "Открыть файл", detail: shortPath(str(p.path, 300)), area: "pc" };
    case "Read":
    case "Write":
    case "Edit":
      return { icon: { Read: "📖", Write: "📝", Edit: "✏️" }[tool]!, title: { Read: "Прочитал заметку", Write: "Записал заметку", Edit: "Поправил заметку" }[tool]!,
        detail: shortPath(str(p.file_path ?? p.path, 300)), area: "agent" };
    case "Grep":
    case "Glob":
      return { icon: "🔍", title: `Поиск в заметках: ${str(p.pattern)}`, detail: p.path ? shortPath(str(p.path, 300)) : "", area: "agent" };
    case "WebSearch":
      return { icon: "🔎", title: `Поиск в интернете: ${str(p.query)}`, detail: "", area: "web" };
    case "WebFetch":
      return { icon: "🌐", title: "Прочитал страницу", detail: str(p.url), area: "web" };
  }
  if (j.kind === "web") {
    const step = tool.replace(/^browser_/, "");
    const what: Record<string, string> = { navigate: "Открыл страницу", find: "Искал на странице", click: "Нажал на странице",
      type: "Ввёл текст", snapshot: "Посмотрел страницу", wait_for: "Ждал страницу" };
    return { icon: "🌐", title: what[step] ?? `Браузер: ${step}`, detail: str(p.url ?? p.text ?? p.element ?? ""), area: "web" };
  }
  return { icon: "🔧", title: tool || "Действие", detail: pairs(p), area: "other" };
}
