import { describe, expect, it } from "vitest";
import { parseEntry } from "./invite";
import { parseInsets, watchInsets } from "./insets";
import { describe as describeJournal } from "./journal";
import { byHour, gb, kindOf, segmentFor, today } from "./recordings";
import { Gate, Jitter, callVolume, saveCallVolume, shouldSend } from "./intercom";
import { cameraAllowed, cameraFacing, deviceId, deviceLabel, frameSize, saveCameraAllowed, saveCameraFacing, showHere } from "./cameras";
import { defaultServer, forgetConn, TAILNET_SERVER, saveConn, storedElsewhere, wsUrl } from "./config";
import type { CodeRun, CodeStep, HomeItem } from "./api";
import {
  appendSteps, busyRun, CHECK_LIMIT, checkPending, costShare, costText, diffLines, driftAction, elapsed, expireChecks, fileNums,
  flagText, lastSeq, needsDiff, pinOf, probeChecks, projectRuns, reasonText, runChip, safeUrl, seedRuns, settleConfirmation,
  skippedText, staleRuns, STEP_RING, testsBadge, upsertRun,
} from "./code";
import { Desktop } from "./desktop";
import { rms } from "./audio";
import { Endpointer, Framer, FRAME, PASSIVE } from "./endpoint";
import { COMMAND_WAIT_MS, FOLLOWUP_MS, HandsFree } from "./handsfree";
import { errorText } from "./api";
import { ASLEEP_MS, Reconnecting } from "./events";
import { ErrorLog, humanize, toReport } from "./errors";
import {
  blinkAt, caption as avatarCaption, initial as avatarInitial, reduce as avatarReduce, settle as avatarSettle,
  SUBTITLES_MS, subtitlesVisible,
} from "./avatar";
import { Gesture, levelAt, LONG_MS } from "./gesture";
import { bareTool, describe as describeEntry, salvage } from "./journal";
import { escCloses, wrapFocus } from "./sheet";
import {
  applyItem, cacheable, commandName, deviceStep, fromCache, groupHome, iconOf, layoutRooms, levelOf, nowView, optimistic,
  pillOf,
  pills, quiet, reading, rollback, shortName, snapshot, stateText, tileState, tone,
} from "./home";
import { applyTokens, contrast, cssVars, tokens } from "./tokens";
import { channelName, seconds, shortPath, usd } from "./format";
import { mergeMessages } from "./messages";
import { concat, downsampleToInt16, int16ToFloat32 } from "./pcm";
import { VoiceClient } from "./voice";

describe("pcm", () => {
  it("downsamples 48k → 16k with averaging and clipping", () => {
    const input = new Float32Array([0.3, 0.3, 0.3, -1.5, -1.5, -1.5, 1, 1, 1]);
    expect(Array.from(downsampleToInt16(input, 48000))).toEqual([Math.round(0.3 * 0x7fff), -0x8000, 0x7fff]);
  });
  it("roundtrips int16 → float32", () => {
    const f = int16ToFloat32(new Int16Array([0, 16384, -32768]).buffer);
    expect(Array.from(f)).toEqual([0, 0.5, -1]);
  });
  it("concats chunks", () => {
    expect(Array.from(concat([new Float32Array([1]), new Float32Array([2, 3])]))).toEqual([1, 2, 3]);
  });
});

describe("config", () => {
  it("builds ws urls with token", () => {
    expect(wsUrl({ server: "https://pc.ts.net/", token: "a b" }, "/voice/ws")).toBe("wss://pc.ts.net/voice/ws?token=a+b");
    expect(wsUrl({ server: "http://127.0.0.1:8000", token: "t" }, "/events/ws")).toBe("ws://127.0.0.1:8000/events/ws?token=t");
  });
  it("uses core origin when served from /app", () => {
    expect(defaultServer({ origin: "https://pc.ts.net", pathname: "/app/" })).toBe("https://pc.ts.net");
    expect(defaultServer({ origin: "http://tauri.localhost", pathname: "/" }, "Mozilla/5.0 (X11; Linux x86_64)")).toBe("http://127.0.0.1:8000");
  });
  it("phone app goes to the core through the tailnet", () => {
    const android = "Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36 Chrome/140 Mobile Safari/537.36";
    expect(defaultServer({ origin: "http://tauri.localhost", pathname: "/" }, android)).toBe(TAILNET_SERVER);
    expect(defaultServer({ origin: "https://pc.ts.net", pathname: "/app/" }, android)).toBe("https://pc.ts.net");
  });
});

describe("messages", () => {
  it("merges without duplicates, ordered by id", () => {
    const m = (id: number) => ({ id, ts: id, channel: "app", role: "user" as const, text: String(id) });
    expect(mergeMessages([m(1), m(3)], [m(2), m(3)]).map((x) => x.id)).toEqual([1, 2, 3]);
  });
});

class FakeSock {
  readyState = 1;
  binaryType = "";
  sent: unknown[] = [];
  onopen: ((e: unknown) => void) | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  onerror: ((e: unknown) => void) | null = null;
  send(d: unknown) {
    this.sent.push(d);
  }
  close() {
    this.onclose?.({ code: 1000 });
  }
  emit(d: unknown) {
    this.onmessage?.({ data: typeof d === "string" || d instanceof ArrayBuffer ? d : JSON.stringify(d) });
  }
}

describe("voice client", () => {
  it("plays only the current turn and cancels stale audio", async () => {
    const sock = new FakeSock();
    const audio: number[] = [];
    const phrases: string[] = [];
    let done = 0;
    const v = new VoiceClient(() => "ws://x", {
      audio: (b) => audio.push(b.byteLength),
      phrase: (t) => phrases.push(t),
      done: () => done++,
    }, () => sock);
    const p = v.connect();
    sock.emit({ type: "hello", tts: true, stt: true, sample_rate: 22050 });
    await p;
    expect(v.sampleRate).toBe(22050);

    await v.sendText("первый");
    sock.emit({ type: "start", turn: 1 });
    sock.emit({ type: "text", turn: 1, text: "Раз." });
    sock.emit({ type: "audio", turn: 1, bytes: 4 });
    sock.emit(new ArrayBuffer(4));
    expect(v.busy).toBe(true);

    await v.sendText("второй"); // перебили: старый ход отменяется
    expect(JSON.parse(sock.sent[1] as string)).toEqual({ type: "cancel" });
    sock.emit({ type: "audio", turn: 1, bytes: 8 });
    sock.emit(new ArrayBuffer(8)); // хвост первого хода — игнор
    sock.emit({ type: "done", turn: 1 });
    sock.emit({ type: "text", turn: 2, text: "Два." });
    sock.emit({ type: "audio", turn: 2, bytes: 6 });
    sock.emit(new ArrayBuffer(6));
    sock.emit({ type: "done", turn: 2 });

    expect(audio).toEqual([4, 6]);
    expect(phrases).toEqual(["Раз.", "Два."]);
    expect(done).toBe(1);
    expect(v.busy).toBe(false);
  });

  it("rejects on bad token", async () => {
    const sock = new FakeSock();
    const v = new VoiceClient(() => "ws://x", {}, () => sock);
    const p = v.connect();
    sock.onclose?.({ code: 4401 });
    await expect(p).rejects.toThrow("Неверный токен");
  });
});

describe("format", () => {
  it("shortens paths", () => {
    expect(shortPath("/tmp/x/vault/10_Projects/demo.md")).toBe("10_Projects/demo.md");
    expect(shortPath("D:\\Docs\\finance\\Бюджет.xlsx")).toBe("…/finance/Бюджет.xlsx");
    expect(shortPath("a/b")).toBe("a/b");
  });
});

describe("intercom sound quality", () => {
  it("does not send room hiss, sends speech and keeps word endings", () => {
    const g = new Gate();
    let t = 0;
    for (let i = 0; i < 100; i++) expect(g.pass(0.003, (t += 20))).toBe(false); // тихое шипение
    expect(g.pass(0.05, (t += 20))).toBe(true); // голос
    expect(g.pass(0.003, (t += 200))).toBe(true); // пауза между словами — ещё шлём
    expect(g.pass(0.003, (t += 300))).toBe(false); // замолчал — тишину не шлём
  });
  it("plays network chunks smoothly: a reserve first, then back to back", () => {
    const j = new Jitter();
    const chunk = () => new Int16Array(320); // 20 мс
    for (let i = 0; i < 3; i++) j.push(chunk());
    expect(j.take(10)).toBeNull(); // копим до 80 мс
    j.push(chunk());
    const first = j.take(10)!;
    expect(first.pcm.length).toBe(1280);
    expect(first.at).toBeCloseTo(10.15); // запас 150 мс
    for (let i = 0; i < 4; i++) j.push(chunk());
    expect(j.take(10.05)!.at).toBeCloseTo(10.23); // встык за первым
    j.push(chunk());
    expect(j.take(20, true)!.at).toBeCloseTo(20.15); // была пауза — снова запас
  });
});

describe("intercom volume", () => {
  it("is louder by default, stays within 1–5 and is remembered", () => {
    const m = new Map<string, string>();
    const s = { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) };
    expect(callVolume(s)).toBe(3);
    expect(saveCallVolume(9, s)).toBe(5);
    expect(callVolume(s)).toBe(5);
    expect(saveCallVolume(0, s)).toBe(1);
  });
});

describe("intercom: who sends sound", () => {
  it("the caller talks only while holding the button", () => {
    expect(shouldSend("caller", true, 0, 1000)).toBe(true);
    expect(shouldSend("caller", false, 0, 1000)).toBe(false);
  });
  it("the other side is heard, except while the caller's voice is playing there (no echo)", () => {
    expect(shouldSend("callee", false, 0, 10_000)).toBe(true);
    expect(shouldSend("callee", false, 9_900, 10_000)).toBe(false);
  });
});

describe("camera recordings", () => {
  const segs = [
    { file: "a.mp4", start: 1000, end: 1600, size: 1, live: false },
    { file: "b.mp4", start: 1600, end: 2200, size: 1, live: true },
  ];
  it("finds the segment of an event and starts a little earlier", () => {
    expect(segmentFor(segs, 1700)).toEqual({ seg: segs[1], offset: 97 });
    expect(segmentFor(segs, 1001)?.offset).toBe(0);
    expect(segmentFor(segs, 500)).toBeNull();
  });
  it("formats sizes and dates", () => {
    expect(gb(1.5 * 1024 ** 3)).toBe("1.5 ГБ");
    expect(gb(30 * 1024 ** 3)).toBe("30 ГБ");
    expect(today(new Date(2026, 11, 1))).toBe("2026-12-01");
  });
});

describe("show the camera on the right screen", () => {
  const pc = { label: "Компьютер", desktop: true, visible: false };
  const tab = { label: "Планшет", desktop: false, visible: true };
  it("goes where it was asked", () => {
    expect(showHere({ device: "на планшете".replace("на ", "") }, tab)).toBe(true);
    expect(showHere({ device: "планшет" }, pc)).toBe(false);
    const tvMe = { label: "Телевизор", desktop: false, visible: false };
    expect(showHere({ device: "на телевизоре".replace("на ", "") }, tvMe)).toBe(true);
    expect(showHere({ device: "тв" }, tvMe)).toBe(true);
    expect(showHere({ device: "тв" }, tab)).toBe(false);
    expect(showHere({ device: "компьютер" }, pc)).toBe(true);
  });
  it("voice from the PC goes to the PC, a request from the app — to the open app", () => {
    expect(showHere({ channel: "voice" }, pc)).toBe(true);
    expect(showHere({ channel: "voice" }, tab)).toBe(false);
    expect(showHere({ channel: "app" }, tab)).toBe(true);
    expect(showHere({ channel: "app" }, { ...tab, visible: false })).toBe(false);
  });
});

describe("camera of this device", () => {
  const mem = () => {
    const m = new Map<string, string>();
    return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) };
  };
  it("is off until allowed here, and remembers the side", () => {
    const s = mem();
    expect(cameraAllowed(s)).toBe(false);
    saveCameraAllowed(true, s);
    expect(cameraAllowed(s)).toBe(true);
    expect(cameraFacing(s)).toBe("environment");
    saveCameraFacing("user", s);
    expect(cameraFacing(s)).toBe("user");
  });
  it("keeps one device id and names the device for the list", () => {
    const s = mem();
    const first = deviceId(s, () => "abcd1234");
    expect(deviceId(s, () => "other999")).toBe(first);
    expect(deviceLabel("Mozilla/5.0 (Linux; Android 12; TGR-W09)", 866)).toBe("Планшет");
    expect(deviceLabel("Mozilla/5.0 (Linux; Android 12; CET-LX9)", 377, "Кухня")).toBe("Телефон · Кухня");
    expect(deviceLabel("Mozilla/5.0 (X11; Linux x86_64)", 1920)).toBe("Компьютер");
    expect(deviceLabel("Mozilla/5.0 (Linux; Android 14; MiTV-MOEU1)", 1080, "", true)).toBe("Телевизор");
  });
  it("scales frames down keeping proportions", () => {
    expect(frameSize(1920, 1080)).toEqual([960, 540]);
    expect(frameSize(720, 1280)).toEqual([540, 960]);
    expect(frameSize(640, 480)).toEqual([640, 480]);
  });
});

describe("camera journal", () => {
  it("names camera actions and costs in plain words", () => {
    expect(describeJournal({ kind: "tool", name: "camera_record", text: '{"source": "pc", "on": true}' }).title).toBe("Вебкамера ПК — запись включена");
    expect(describeJournal({ kind: "tool", name: "intercom_call", text: "{}" }).title).toBe("Разговор с устройством");
    expect(describeJournal({ kind: "summary", name: "", text: '{"cost_usd": 0.000606}' })).toMatchObject({ title: "Сводка по камерам", detail: "$0.0006" });
  });
});

describe("system bar insets from the Android shell", () => {
  it("parses what the shell sends and ignores junk", () => {
    expect(parseInsets("24,0,16.5,0")).toEqual({ top: 24, right: 0, bottom: 16.5, left: 0 });
    expect(parseInsets("x,-3")).toEqual({ top: 0, right: 0, bottom: 0, left: 0 });
  });
  it("sets CSS variables and follows changes; without the bridge does nothing", () => {
    const set: Record<string, string> = {};
    const root = { style: { setProperty: (k: string, v: string) => (set[k] = v) } } as unknown as HTMLElement;
    let raw = "30,0,0,0";
    const host = new EventTarget() as EventTarget & { JarvisInsets?: { get(): string } };
    host.JarvisInsets = { get: () => raw };
    watchInsets(root, host);
    expect(set["--inset-top"]).toBe("30px");
    raw = "40,0,20,0";
    host.dispatchEvent(new Event("jarvis:insets"));
    expect([set["--inset-top"], set["--inset-bottom"]]).toEqual(["40px", "20px"]);
    const bare: Record<string, string> = {};
    watchInsets({ style: { setProperty: (k: string, v: string) => (bare[k] = v) } } as unknown as HTMLElement, new EventTarget());
    expect(bare).toEqual({});
  });
});

describe("single sign-in field", () => {
  const S = "https://pc.ts.net";
  it("takes a scanned or pasted invite link with its own core address", () => {
    expect(parseEntry("https://home.ts.net/app/#join=ABCD-EFGH", S)).toEqual({ server: "https://home.ts.net", code: "ABCD-EFGH" });
    expect(parseEntry("https://home.ts.net/app/", S)).toBeNull();
  });
  it("takes a typed code however it was typed", () => {
    expect(parseEntry(" abcd efgh ", S)).toEqual({ server: S, code: "ABCD-EFGH" });
    expect(parseEntry("ABCD-EFGH", S)).toEqual({ server: S, code: "ABCD-EFGH" });
  });
  it("takes a long owner token and refuses junk", () => {
    const token = "x".repeat(20) + "_-Yz09";
    expect(parseEntry(token, S)).toEqual({ server: S, token });
    expect(parseEntry("ABC", S)).toBeNull();
    expect(parseEntry("два слова тут", S)).toBeNull();
  });
});

describe("desktop shell bridge", () => {
  it("is absent in a browser: calls return empty values instead of failing", async () => {
    const d = new Desktop({});
    expect(d.present).toBe(false);
    expect(await d.localConn()).toBeNull();
    expect(await d.services()).toEqual([]);
    expect(await d.autostart()).toBeNull();
    expect(await d.serviceAction("jarvis-core", "restart")).toEqual([]);
  });
  it("passes commands to the shell and survives commands a platform lacks", async () => {
    const calls: unknown[] = [];
    const invoke = async (cmd: string, args?: Record<string, unknown>) => {
      calls.push([cmd, args]);
      if (cmd === "local_conn") return { server: "http://127.0.0.1:8010", token: "t" };
      if (cmd === "service_action") throw "Unit jarvis-x.service not found";
      throw new Error("unknown command");
    };
    const d = new Desktop({ __TAURI__: { core: { invoke } } });
    expect(d.present).toBe(true);
    expect(await d.localConn()).toEqual({ server: "http://127.0.0.1:8010", token: "t" });
    expect(await d.autostart()).toBeNull(); // на телефоне автозапуска нет — блок просто не показываем
    await d.setAutostart(true);
    expect(calls[calls.length - 1]).toEqual(["plugin:autostart|enable", undefined]);
    await expect(d.serviceAction("jarvis-x", "start")).rejects.toThrow("not found");
  });
  it("knows a phone shell: no owner's PC behind it", () => {
    const invoke = async () => null;
    const phone = { userAgent: "Mozilla/5.0 (Linux; Android 12; CET-LX9) AppleWebKit/537.36 Chrome/114 Mobile Safari/537.36" };
    expect(new Desktop({ __TAURI__: { core: { invoke } }, navigator: phone }).mobile).toBe(true);
    expect(new Desktop({ __TAURI__: { core: { invoke } }, navigator: { userAgent: "Mozilla/5.0 (X11; Linux x86_64)" } }).mobile).toBe(false);
    expect(new Desktop({ navigator: phone }).mobile).toBe(false); // браузер на телефоне — не оболочка
  });
});

describe("format", () => {
  it("names small sums in words and prints seconds the Russian way", () => {
    expect([usd(0), usd(0.004), usd(0.0721)]).toEqual(["$0", "меньше цента", "$0.07"]);
    expect([seconds(0.13), seconds(null)]).toEqual(["0,13 с", "—"]);
  });
});

describe("home tab layout", () => {
  const row = (over: Partial<HomeItem>): HomeItem => ({
    entity_id: "switch.x", domain: "switch", kind: "", name: "Свет", device: "", area: "Зал", control: true,
    available: true, exposed: false, secondary: false, state: "on", on: true, unit: "", ...over,
  });
  it("groups rows by room and device, folds big devices, hides device settings until asked", () => {
    const grill = (n: number, secondary = false) =>
      row({ entity_id: `switch.g${n}`, name: `Гриль Режим ${n}`, device: "Гриль", area: "Кухня", secondary });
    const items = [row({}), row({ entity_id: "light.l", name: "Лампа" }), grill(1), grill(2), grill(3), grill(4), grill(5, true)];
    const rooms = groupHome(items, false);
    expect(rooms.map((r) => r.name)).toEqual(["Зал", "Кухня"]);
    expect(rooms[0].groups.map((g) => g.items.length)).toEqual([1, 1]); // без устройства — каждая строка сама по себе
    expect(rooms[1].groups).toHaveLength(1);
    expect([rooms[1].groups[0].items.length, rooms[1].groups[0].fold]).toEqual([4, true]);
    expect(groupHome(items, true)[1].groups[0].items).toHaveLength(5);
  });
  it("drops the device name repeated in a row and describes the state", () => {
    expect(shortName(row({ name: "Гриль Подогрев", device: "Гриль" }), true)).toBe("Подогрев");
    expect(shortName(row({ name: "Гриль Подогрев", device: "Гриль" }), false)).toBe("Гриль Подогрев");
    expect(shortName(row({ name: "Гриль", device: "Гриль" }), true)).toBe("Гриль");
    expect(stateText(row({ on: true, brightness: 40 }))).toBe("включено · яркость 40%");
    expect(stateText(row({ on: false, brightness: 40 }))).toBe("выключено");
    expect(stateText(row({ control: false, on: null, state: "21.5", unit: "°C" }))).toBe("21.5 °C");
    expect(stateText(row({ available: false }))).toBe("недоступно");
    expect(stateText(row({ domain: "button", on: null, state: "" }))).toBe("");
  });
});

describe("live home and commands", () => {
  const row = (over: Partial<HomeItem>): HomeItem => ({
    entity_id: "light.l", domain: "light", kind: "", name: "Лампа", device: "", area: "Зал", control: true,
    available: true, exposed: false, secondary: false, state: "on", on: true, unit: "", ...over,
  });
  it("applies an event to its row and asks for a snapshot when the row is unknown", () => {
    const items = [row({}), row({ entity_id: "switch.s", domain: "switch", name: "Свет" })];
    expect(applyItem(items, row({ on: false, brightness: 10 }))).toBe(true);
    expect([items[0].on, items[0].brightness, items[1].entity_id]).toEqual([false, 10, "switch.s"]);
    expect(applyItem(items, row({ entity_id: "light.new" }))).toBe(false);
  });
  it("shows the command at once and restores the row when it fails", () => {
    const lamp = row({ on: false, brightness: 30 });
    const before = snapshot(lamp);
    expect(optimistic(lamp, "brightness", 80)).toBe(true); // яркость включает лампу
    expect([lamp.on, lamp.brightness]).toEqual([true, 80]);
    rollback(lamp, before);
    expect([lamp.on, lamp.brightness]).toEqual([false, 30]);
    expect(optimistic(lamp, "toggle")).toBe(true);
    expect(optimistic(row({ domain: "media_player", volume: 20 }), "volume", 55)).toBeNull(); // громкость «вкл» не меняет
    const button = row({ domain: "button", on: null });
    expect(optimistic(button, "on")).toBeNull();
    expect(button.on).toBeNull();
  });
  it("sums the home up in pills and filters by them", () => {
    const items = [
      row({}), row({ entity_id: "light.2", on: false }),
      row({ entity_id: "switch.a", domain: "switch" }), row({ entity_id: "switch.b", domain: "switch", secondary: true }),
      row({ entity_id: "media_player.m", domain: "media_player" }),
      row({ entity_id: "sensor.t1", domain: "sensor", kind: "temperature", control: false, on: null, state: "21.5" }),
      row({ entity_id: "sensor.t2", domain: "sensor", kind: "temperature", control: false, on: null, state: "22.5" }),
      row({ entity_id: "switch.gone", domain: "switch", available: false, on: null }),
      row({ entity_id: "button.ir", domain: "button", available: false, on: null }), // пульт без связи — не поломка дома
    ];
    expect(pills(items).map((p) => p.text)).toEqual(["💡 1 вкл", "🔌 1 вкл", "🔊 1", "🌡 22,0°", "⚠ 1 не на связи"]);
    expect(items.filter((i) => pillOf(i) === "light").map((i) => i.entity_id)).toEqual(["light.l"]);
    expect(pills([row({ on: false })])).toEqual([]);
    expect([tone(items[0]), tone(items[2]), tone(items[4])]).toEqual(["light", "ok", "ai"]);
  });
  it("caches rooms and rows only, never vendor accounts", () => {
    const raw = cacheable({ areas: ["Зал"], items: [row({})], integrations: [{ title: "me@example.com" }] } as never);
    expect(raw).not.toContain("example.com");
    expect(fromCache(raw)).toMatchObject({ url: "", areas: ["Зал"], integrations: [], discovered: [] });
    expect([fromCache(null), fromCache("{"), fromCache('{"items":1}')]).toEqual([null, null, null]);
  });
});

describe("design tokens", () => {
  it("keeps text readable: WCAG AA on every surface", () => {
    const c = tokens.color;
    for (const surface of [c.bg, c.surface, c["surface-2"]]) {
      expect(contrast(c.text, surface)).toBeGreaterThanOrEqual(4.5);
      expect(contrast(c.muted, surface)).toBeGreaterThanOrEqual(4.5);
      for (const semantic of [c.light, c.cool, c.heat, c.ok, c.danger, c.ai]) {
        expect(contrast(semantic, surface)).toBeGreaterThanOrEqual(3); // значки и акценты
      }
    }
    expect(contrast(c["accent-text"], c.accent)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(c["mine-text"], c.mine)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(c.bg, c.danger)).toBeGreaterThanOrEqual(4.5); // счётчик на красном
    expect(c.bg.toUpperCase()).not.toBe("#000000");
  });
  it("turns tokens into CSS variables", () => {
    const vars = cssVars();
    expect(vars["--bg"]).toBe(tokens.color.bg);
    expect(vars["--motion"]).toMatch(/ms ease-out$/);
    const set: Record<string, string> = {};
    applyTokens({ style: { setProperty: (k, v) => (set[k] = v) } });
    expect(set).toEqual(vars);
  });
});

describe("where the token lives", () => {
  it("keeps a manual connection to another core, drops a copy of the local one", () => {
    const store = new Map<string, string>();
    (globalThis as any).localStorage = {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => void store.set(k, v),
      removeItem: (k: string) => void store.delete(k),
    };
    const local = { server: "http://127.0.0.1:8010", token: "local" };
    expect(storedElsewhere(local)).toBe(false); // ничего не сохранено
    saveConn({ server: "http://127.0.0.1:8010/", token: "copy" });
    expect(storedElsewhere(local)).toBe(false); // тот же сервер — это копия, её можно забыть
    forgetConn();
    expect(store.size).toBe(0);
    saveConn({ server: "https://pc.ts.net", token: "remote" });
    expect(storedElsewhere(local)).toBe(true);
    delete (globalThis as any).localStorage;
  });
});

describe("tile gestures and layout", () => {
  const row = (over: Partial<HomeItem>): HomeItem => ({
    entity_id: "light.l", domain: "light", kind: "", name: "Лампа", device: "", area: "Зал", control: true,
    available: true, exposed: false, secondary: false, state: "on", on: true, unit: "", ...over,
  });
  it("tells a tap from a drag, a long press and a page scroll", () => {
    const g = new Gesture();
    g.down(100, 100, 0);
    expect(g.move(104, 101, true)).toBe(false); // дрожание пальца — ещё не протяжка
    expect(g.up(120)).toBe("tap");
    g.down(100, 100, 0);
    expect(g.move(130, 102, true)).toBe(true);
    expect(g.up(300)).toBe("drag");
    g.down(100, 100, 0);
    expect(g.up(LONG_MS + 1)).toBe("long");
    g.down(100, 100, 0);
    expect(g.move(102, 140, true)).toBe(false); // вертикаль — прокрутка страницы
    expect(g.move(160, 140, true)).toBe(false);
    expect(g.up(200)).toBe("none");
    g.down(100, 100, 0);
    expect(g.move(125, 100, false)).toBe(false); // у выключателя уровня нет — это всё ещё нажатие
    expect(g.up(100)).toBe("tap");
    g.down(100, 100, 0);
    g.cancel();
    expect([g.still, g.up(50)]).toEqual([false, "none"]);
  });
  it("maps the finger position to a level between 1 and 100", () => {
    expect([levelAt(0, 0, 200), levelAt(100, 0, 200), levelAt(200, 0, 200), levelAt(500, 0, 200), levelAt(50, 100, 200)]).toEqual([1, 50, 100, 100, 1]);
    expect(levelAt(10, 0, 0)).toBe(1);
  });
  it("knows which level a tile drags", () => {
    expect(levelOf(row({ dimmable: true, brightness: 40 }))).toEqual({ action: "brightness", value: 40 });
    expect(levelOf(row({ dimmable: true, on: false, brightness: 40 }))).toEqual({ action: "brightness", value: 0 });
    expect(levelOf(row({ dimmable: false }))).toBeNull();
    expect(levelOf(row({ domain: "media_player", volume: 30 }))).toEqual({ action: "volume", value: 30 });
    expect(levelOf(row({ domain: "cover", position: 70 }))).toEqual({ action: "position", value: 70 });
    expect(levelOf(row({ dimmable: true, available: false }))).toBeNull();
  });
  it("lays a room out: tiles, readings in the header, big devices folded", () => {
    const remote = (n: number) => row({ entity_id: `button.b${n}`, domain: "button", name: `Пульт ${n}`, device: "Пульт", on: null });
    const items = [
      row({}), row({ entity_id: "light.2", on: true }),
      row({ entity_id: "sensor.t", domain: "sensor", kind: "temperature", control: false, on: null, state: "21", unit: "°C" }),
      row({ entity_id: "sensor.gone", domain: "sensor", kind: "humidity", control: false, on: null, available: false }),
      remote(1), remote(2), remote(3), remote(4),
    ];
    const [hall] = layoutRooms(groupHome(items, false));
    expect(hall.tiles.map((i) => i.entity_id)).toEqual(["light.l", "light.2"]);
    expect(hall.sensors.map((i) => i.entity_id)).toEqual(["sensor.t"]); // недоступный датчик в заголовок не идёт
    expect([hall.folded.length, hall.folded[0].items.length, hall.lightsOn.length]).toEqual([1, 4, 2]);
  });
  it("shows on the Now screen only what is on or lost", () => {
    const items = [
      row({}), row({ entity_id: "light.off", on: false }),
      row({ entity_id: "switch.cfg", domain: "switch", secondary: true }),          // настройка устройства — не «сейчас»
      row({ entity_id: "switch.gone", domain: "switch", available: false, on: null }),
      row({ entity_id: "button.ir", domain: "button", available: false, on: null }), // пульт без связи — не поломка
      row({ entity_id: "sensor.t", domain: "sensor", kind: "temperature", control: false, on: null }),
    ];
    const now = nowView(items);
    expect(now.active.map((i) => i.entity_id)).toEqual(["light.l"]);
    expect(now.offline.map((i) => i.entity_id)).toEqual(["switch.gone"]);
    expect(nowView([row({ on: false })])).toEqual({ active: [], offline: [], busy: [] });
  });
  it("keeps a many-row device from flooding the summary and the Now screen", () => {
    const grill = (n: number, on: boolean) =>
      row({ entity_id: `switch.g${n}`, domain: "switch", name: `Гриль режим ${n}`, device: "Гриль", area: "Кухня", on });
    const items = [row({}), grill(1, true), grill(2, true), grill(3, false), grill(4, true)];
    expect(quiet(items).map((i) => i.entity_id)).toEqual(["light.l"]);
    expect(pills(items).map((p) => p.text)).toEqual(["💡 1 вкл"]); // три «включённых» режима гриля — не три розетки
    const now = nowView(items);
    expect(now.active.map((i) => i.entity_id)).toEqual(["light.l"]);
    expect(now.busy.map((g) => [g.device, g.items.length])).toEqual([["Гриль", 3]]); // гриль — одной строкой
    const small = [row({ entity_id: "switch.a", domain: "switch", device: "Розетка" }), row({ entity_id: "sensor.w", domain: "sensor", control: false, on: null, device: "Розетка" })];
    expect(quiet(small)).toHaveLength(2); // у обычной розетки две строки — она остаётся
  });
  it("rounds sensor readings for people", () => {
    const sensor = (state: string, unit = "") => row({ domain: "sensor", control: false, on: null, state, unit });
    expect([reading(sensor("0.07300000000000001", "kWh")), reading(sensor("21.5", "°C")), reading(sensor("0.0", "W")),
      reading(sensor("open")), reading(sensor(""))]).toEqual(["0,07 kWh", "21,5 °C", "0 W", "open", ""]);
  });
  it("keeps the tile caption short", () => {
    expect([tileState(row({ dimmable: true, brightness: 40 })), tileState(row({ on: false })), tileState(row({ dimmable: false })),
      tileState(row({ available: false })), tileState(row({ domain: "button", on: null })),
      tileState(row({ domain: "media_player", on: false, volume: 30 }))]).toEqual(["40%", "выключено", "включено", "нет связи", "нажать", "выкл · 30%"]);
  });
  it("picks icons by meaning and builds a voice command for a device", () => {
    expect([iconOf(row({})), iconOf(row({ domain: "switch", kind: "outlet" })), iconOf(row({ domain: "media_player", name: "TV" })),
      iconOf(row({ domain: "sensor", kind: "temperature" })), iconOf(row({ domain: "weird" }))]).toEqual(["💡", "🔌", "📺", "🌡", "⚙️"]);
    expect(deviceStep(row({}), "on")).toEqual({ on: { name: "Лампа", area: "Зал" } });
    expect(deviceStep(row({ area: "" }), "off")).toEqual({ off: "Лампа" });
    expect([commandName("уютный свет!"), commandName("  «кино»  "), commandName("!!!")]).toEqual(["Уютный свет", "Кино", ""]);
  });
});


describe("journal in plain words", () => {
  const e = (kind: string, name: string, payload: unknown) => ({ kind, name, text: typeof payload === "string" ? payload : JSON.stringify(payload) });
  const names = (id: string) => ({ "switch.spalnia_elka": "Ёлка" })[id] ?? id;
  it("names devices and actions instead of showing JSON", () => {
    expect(describeEntry(e("tool", "home_panel", { entity_id: "switch.spalnia_elka", action: "off", value: null }), names))
      .toMatchObject({ title: "Ёлка — выключить", area: "home" });
    expect(describeEntry(e("tool", "home_panel", { entity_id: "light.l", action: "brightness", value: 40, by: "Маша" }), () => "Лампа"))
      .toMatchObject({ title: "Лампа — яркость 40%", detail: "с вкладки «Дом» (Маша)" });
    expect(describeEntry(e("tool", "mcp__home__intent__HassTurnOn", { name: "Ёлка" })).title).toBe("Ёлка — включить");
    expect(describeEntry(e("tool", "mcp__home__homeassistant__GetLiveContext", {})).title).toBe("Посмотрел состояние дома");
    expect(describeEntry(e("tool", "schedule_set", { kind: "alarm", at: "2026-11-19 07:15" })).title).toBe("Будильник на 07:15");
    expect(describeEntry(e("tool", "schedule_set", { kind: "timer", in_seconds: 600 })).title).toBe("Таймер через 10 мин");
    expect(describeEntry(e("alert", "timer", { id: 29, text: "Таймер на 3 секунды" })).title).toBe("Таймер на 3 секунды");
    expect(describeEntry(e("tool", "mcp__jarvis__pc_media", { action: "stop" })).title).toBe("Плеер — стоп");
    expect(describeEntry(e("tool", "Grep", { pattern: "отпуск", path: "/x/vault/10_Projects/a.md", output_mode: "content" })))
      .toMatchObject({ title: "Поиск в заметках: отпуск", detail: "10_Projects/a.md" });
    expect(describeEntry(e("web", "browser_navigate", { url: "https://ru.wikipedia.org/wiki/Канберра" })))
      .toMatchObject({ title: "Открыл страницу", area: "web" });
    expect(describeEntry(e("tool", "access_revoke", { name: "Маша", role: "resident" })).title).toBe("Забран доступ: Маша");
  });
  it("never shows raw JSON even for an unknown tool", () => {
    const got = describeEntry(e("tool", "mcp__other__strange_tool", { city: "Москва", days: 3, flow_id: "X", empty: "" }));
    expect(got.title).toBe("strange_tool");
    expect(got.detail).toBe("city: Москва · days: 3");
    expect(got.detail).not.toMatch(/[{}"]/);
    expect(describeEntry(e("tool", "x", "не json")).detail).toBe("не json");
    expect(describeEntry(e("denied", "Bash", { reason: "запрещено" }))).toMatchObject({ bad: true, detail: "запрещено" });
    expect(bareTool("mcp__home__intent__HassTurnOff")).toBe("HassTurnOff");
  });
});

describe("claude code runs", () => {
  const run = (over: Partial<CodeRun> = {}): CodeRun => ({
    id: "r1", project: "jarvis", task: "почини тест", state: "running", branch: "jarvis/jarvis-20261120-r1ab", base_sha: "abc1234def",
    base_fallback: false, budget_usd: 2, cost_usd: null, cost_estimated: false, est_usd: 0.31, turns: 4, started: 1000, finished: null,
    summary: "", files: [], added: 0, removed: 0, skipped: [], flags: [], tests: { ok: null, tail: "", ran: false }, ship_mode: "pr",
    confirm_id: null, commit_sha: "", pushed: false, pr_url: "", error: "", ...over,
  });
  const step = (seq: number): CodeStep => ({ run_id: "r1", seq, ts: seq, kind: "bash", tool: "Bash", title: `шаг ${seq}`, detail: "", ok: true });

  it("upserts a run from code_run and says when the state changed", () => {
    const first = upsertRun({}, run());
    expect(first.changed).toBe(true);
    const cost = upsertRun(first.runs, run({ est_usd: 0.5, turns: 5 }));
    expect(cost.changed).toBe(false); // только цена и ход — реестр проектов не перечитываем
    expect(cost.runs.r1.turns).toBe(5);
    expect(upsertRun(cost.runs, run({ state: "review" })).changed).toBe(true);
  });
  it("seeds runs from hello and keeps the others", () => {
    const runs = seedRuns({ old: run({ id: "old", state: "shipped" }) }, [run()]);
    expect(Object.keys(runs).sort()).toEqual(["old", "r1"]);
    expect(seedRuns(runs, undefined)).toEqual(runs);
  });
  it("appends steps without duplicates, in order, as a ring of 300", () => {
    let steps = appendSteps([], [step(2), step(1)]);
    steps = appendSteps(steps, [step(2), step(3)]);
    expect(steps.map((s) => s.seq)).toEqual([1, 2, 3]);
    expect(lastSeq(steps)).toBe(3);
    expect(lastSeq(undefined)).toBe(0);
    const many = appendSteps([], Array.from({ length: 350 }, (_, i) => step(i + 1)));
    expect(many.length).toBe(STEP_RING);
    expect(many[0].seq).toBe(51);
    expect(lastSeq(appendSteps(many, [step(351)]))).toBe(351);
  });
  it("shows cost exactly, estimated, or unknown", () => {
    // идёт: cost_usd null, est_usd — оценка
    expect(costText(run())).toBe("≈$0.31 из $2.00");
    expect(costText(run(), true)).toBe("≈$0.31 из $2");
    expect(costText(run({ est_usd: null }))).toBe("≈… из $2.00");
    expect(costShare(run())).toBeCloseTo(0.155);
    expect(costShare(run({ est_usd: null }))).toBe(0);
    expect(costShare(run({ est_usd: 5 }))).toBe(1);
    // закончился: точный итог; оценка, если итога от Claude Code не было
    const done = { state: "review" as const, finished: 2000, est_usd: null };
    expect(costText(run({ ...done, cost_usd: 0.37 }))).toBe("$0.37 из $2.00");
    expect(costText(run({ ...done, cost_usd: 0.37, cost_estimated: true }))).toBe("≈$0.37 из $2.00");
    expect(costShare(run({ ...done, cost_usd: 0.5 }))).toBe(0.25);
    expect(costText(run({ ...done, state: "failed", cost_usd: 0 }))).toBe("$0.00 из $2.00");
  });
  it("never shows a running run as a final $0.00 (older core: cost_usd 0 while running)", () => {
    expect(costText(run({ cost_usd: 0, est_usd: 0.31 }))).toBe("≈$0.31 из $2.00");
    expect(costText(run({ cost_usd: 0, est_usd: null }))).toBe("≈… из $2.00");
    expect(runChip(run({ cost_usd: 0 }), 1133)?.text).toBe("⏳ работает · 2:13 · ≈$0.31 из $2");
    // доработка: прошлые ходы плюс оценка текущего
    expect(costText(run({ cost_usd: 0.4, est_usd: 0.1 }))).toBe("≈$0.50 из $2.00");
    expect(costText(run({ cost_usd: 0.4, est_usd: null }))).toBe("≈$0.40 из $2.00");
    expect(costShare(run({ cost_usd: 0.4, est_usd: 0.1 }))).toBe(0.25);
  });
  it("re-reads runs that left the open set while offline, including ones in review", () => {
    const runs = {
      a: run({ id: "a", state: "running" }), b: run({ id: "b", state: "review" }), c: run({ id: "c", state: "shipped" }),
      d: run({ id: "d", state: "review" }),
    };
    expect(staleRuns(runs, [run({ id: "d", state: "review" })]).sort()).toEqual(["a", "b"]);
    expect(staleRuns(runs, [])).toContain("b"); // одобрили в Telegram, пока телефон был без связи
    expect(staleRuns({}, [run()])).toEqual([]);
  });
  it("only an active run blocks a new task; a stale active_run does not", () => {
    const shipped = run({ id: "old", state: "shipped" });
    const review = run({ id: "rv", state: "review" });
    expect(busyRun([], { old: shipped }, "old")).toBeUndefined(); // закончился, пока не было связи
    expect(busyRun([review], { rv: review }, "rv")).toBeUndefined(); // ждёт решения — ядро новую задачу пустит
    expect(busyRun([], { r1: run() }, "r1")?.id).toBe("r1");
    expect(busyRun([run({ id: "x" })], {}, null)?.id).toBe("x");
    expect(busyRun([], {}, "missing")).toBeUndefined();
  });
  it("reads _code only for projects pinned for runs", () => {
    expect(pinOf({ _code: { pinned: false } })).toBeUndefined();
    expect(pinOf(undefined)).toBeUndefined();
    expect(pinOf({})?.drift?.length).toBeUndefined();
    const pinned = { pinned: true as const, pin_hash: "h", drift: [], blocked: [], ship: "commit" as const, can_push: false,
      visibility: "private", active_run: null, test_cmd: "", build_cmd: "" };
    expect(pinOf({ _code: pinned })).toBe(pinned);
  });
  it("offers «Принять» only for fields the core can change", () => {
    expect(driftAction("test_cmd")).toEqual({ accept: true, hint: "" });
    expect(driftAction("build_cmd").accept).toBe(true);
    for (const f of ["default_branch", "local_path", "repo", "sensitive", "что-то новое"]) {
      const got = driftAction(f);
      expect(got.accept).toBe(false);
      expect(got.hint).toMatch(/не (сменить|меняется)/);
      expect(got.hint).toMatch(/Верните прежнее значение в заметке/);
    }
  });
  it("lets a stuck «Тесты идут…» go after a reconnect or a timeout", () => {
    const checks = { a: { ok: null, tail: "", since: 1000 }, b: { ok: true, tail: "ok" }, c: { ok: null, tail: "", since: 1500 } };
    expect(checkPending(checks.a)).toBe(true);
    expect(checkPending(checks.b)).toBe(false);
    expect(checkPending(undefined)).toBe(false);
    expect(expireChecks(checks, 1000 + CHECK_LIMIT - 1)).toBe(checks); // ещё рано — тот же объект, без перерисовки
    const late = expireChecks(checks, 1000 + CHECK_LIMIT);
    expect(late.a.lost).toBe(true);
    expect(checkPending(late.a)).toBe(false);
    expect(late.c.lost).toBeUndefined();
    expect(late.b).toBe(checks.b);
    const reconnect = expireChecks(checks, 1001, true);
    expect([reconnect.a.lost, reconnect.c.lost, reconnect.b.lost]).toEqual([true, true, undefined]);
  });
  it("shows binary files as such and retries a failed diff", () => {
    expect(fileNums({ path: "logo.png", added: 0, removed: 0, status: "A", binary: true })).toBe("двоичный");
    expect(fileNums({ path: "x.py", added: 3, removed: 1, status: "M", binary: false })).toBe("+3 −1");
    expect(needsDiff(undefined)).toBe(true);
    expect(needsDiff({ text: "", error: "", busy: true })).toBe(false);
    expect(needsDiff({ text: "diff", error: "", busy: false })).toBe(false);
    expect(needsDiff({ text: "", error: "Сервер недоступен", busy: false })).toBe(true);
    expect(needsDiff({ text: "", error: "", busy: false })).toBe(false); // пустой diff — тоже ответ
  });
  it("puts a chip on the project card", () => {
    expect(runChip(run(), 1133)).toMatchObject({ text: "⏳ работает · 2:13 · ≈$0.31 из $2", tone: "ai", pulse: true });
    expect(runChip(run({ state: "review", confirm_id: "c1" }), 0)).toMatchObject({ text: "👀 ждёт вашего «да»", tone: "warn" });
    expect(runChip(run({ state: "blocked", flags: ["secret"] }), 0)).toMatchObject({ text: "⛔ найден секрет", tone: "danger" });
    expect(runChip(run({ state: "shipped", pr_url: "https://github.com/a/b/pull/1" }), 0)).toMatchObject({ text: "✅ PR", tone: "ok" });
    expect(runChip(run({ state: "discarded" }), 0)).toBeNull();
    expect(elapsed({ started: 0, finished: 3725 }, 0)).toBe("1:02:05");
    expect(projectRuns({ a: run({ id: "a", started: 1 }), b: run({ id: "b", started: 2 }), c: run({ id: "c", project: "x" }) }, "jarvis")
      .map((r) => r.id)).toEqual(["b", "a"]);
  });
  it("speaks plainly about tests, flags and links", () => {
    expect(testsBadge({ ok: true, tail: "", ran: true }).text).toBe("тесты ✓");
    expect(testsBadge({ ok: false, tail: "", ran: true }).tone).toBe("danger");
    expect(testsBadge({ ok: null, tail: "", ran: false }).text).toBe("тесты —");
    expect(flagText("base_fallback")).toBe("База локальная — fetch не удался");
    expect(skippedText({ path: "model.bin", reason: "больше 1 МБ" })).toBe("model.bin — больше 1 МБ");
    expect(safeUrl("https://github.com/argokz/jarvis/pull/7")).toBe("https://github.com/argokz/jarvis/pull/7");
    expect(safeUrl("javascript:alert(1)")).toBe("");
    expect(reasonText(run({ state: "failed", error: "упёрся в потолок $2" }))).toBe("упёрся в потолок $2");
  });
  it("marks diff lines for colouring", () => {
    expect(diffLines("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n same").map((l) => l.kind))
      .toEqual(["meta", "meta", "meta", "hunk", "del", "add", "ctx"]);
  });
  it("reads the probe report as a list of checks", () => {
    expect(probeChecks({ checks: { bwrap: true, ssh: { ok: false, detail: "прочитал ключ" } } }))
      .toEqual([{ name: "bwrap", ok: true, detail: "" }, { name: "ssh", ok: false, detail: "прочитал ключ" }]);
    expect(probeChecks([{ name: "env", ok: true }])).toEqual([{ name: "env", ok: true, detail: "" }]);
    expect(probeChecks(null)).toEqual([]);
  });
  it("keeps the confirmation card when the core did not take the answer", async () => {
    const card = (id: string) => ({ id, title: id, details: "", channel: "code-agent", created: 0, expires: 0 });
    const list = [card("a"), card("b")];
    expect(await settleConfirmation(list, "a", async () => ({ ok: true }), async () => [])).toEqual({ list: [card("b")], error: "" });
    const failed = await settleConfirmation(list, "a", async () => { throw new Error("Сервер недоступен"); }, async () => { throw new Error("нет"); });
    expect(failed).toEqual({ list, error: "Сервер недоступен" });
    const closed = await settleConfirmation(list, "a", async () => { throw new Error("404"); }, async () => [card("b")]);
    expect(closed.list.map((c) => c.id)).toEqual(["b"]); // вопрос уже закрыли в другом месте
  });
  it("does not report a double tap as an error", async () => {
    const card = (id: string) => ({ id, title: id, details: "", channel: "code-agent", created: 0, expires: 0 });
    const notFound = Object.assign(new Error("подтверждение не найдено или уже закрыто"), { status: 404 });
    const second = await settleConfirmation([card("a")], "a", async () => { throw notFound; }, async () => []);
    expect(second).toEqual({ list: [], error: "" });
    // 404, а вопрос в списке остался — это настоящая ошибка
    const still = await settleConfirmation([card("a")], "a", async () => { throw notFound; }, async () => [card("a")]);
    expect(still.error).toBe("подтверждение не найдено или уже закрыто");
    // другая ошибка остаётся ошибкой, даже если вопроса уже нет
    const down = Object.assign(new Error("Сервер недоступен"), { status: 0 });
    expect((await settleConfirmation([card("a")], "a", async () => { throw down; }, async () => [])).error).toBe("Сервер недоступен");
  });
  it("keeps Tab inside the sheet and Esc away from drafts", () => {
    expect(wrapFocus(3, 2, false)).toBe(0);
    expect(wrapFocus(3, 0, true)).toBe(2);
    expect(wrapFocus(3, 1, false)).toBe(-1);
    expect(wrapFocus(3, -1, false)).toBe(0); // фокус на самой карточке
    expect(wrapFocus(3, -1, true)).toBe(2);
    expect(wrapFocus(0, -1, false)).toBe(-1);
    expect(escCloses(true, ["", "  "])).toBe(true);
    expect(escCloses(true, ["почини тест"])).toBe(false);
    expect(escCloses(false, [])).toBe(false); // над карточкой проекта открыт запуск
  });
  it("names the channel and describes code journal records", () => {
    expect(channelName("code-agent")).toBe("Claude Code");
    const e = (kind: string, name: string, payload: unknown) => ({ kind, name, text: JSON.stringify(payload) });
    expect(describeEntry(e("code_run", "review", { run: "r1", project: "jarvis", task: "почини тест", cost_usd: 0.42 })))
      .toMatchObject({ icon: "🧑‍💻", title: "Запуск в jarvis: ждёт решения, $0.42", detail: "почини тест", area: "code" });
    expect(describeEntry(e("code_tool", "Edit", { run: "r1", summary: "jarvis/agent.py" })))
      .toMatchObject({ title: "Правка jarvis/agent.py", area: "code" });
    expect(describeEntry(e("code_tool", "Bash", { run: "r1", summary: "pytest -q" })).title).toBe("Команда: pytest -q");
    expect(describeEntry(e("code_denied", "Bash", { run: "r1", target: "git push", reason: "коммит делает Jarvis" })))
      .toMatchObject({ title: "Отказано: Bash", detail: "git push — коммит делает Jarvis", area: "code", bad: true });
  });
  it("keeps the project and task of a journal record the core cut at 300 characters", () => {
    const cut = (payload: unknown) => JSON.stringify(payload).slice(0, 300);
    const long = { run: "r1", project: "jarvis", task: "почини\nтест «пустой список»\n".repeat(20), cost_usd: 0.42 };
    const got = describeEntry({ kind: "code_run", name: "review", text: cut(long) });
    expect(got.title).toBe("Запуск в jarvis: ждёт решения");
    expect(got.detail.startsWith("почини\nтест «пустой список»")).toBe(true);
    expect(got.detail).not.toMatch(/[{}]/);
    const denied = cut({ run: "r1", target: "cat " + "x".repeat(150), reason: "чтение вне копии запрещено: " + "y".repeat(200) });
    expect(describeEntry({ kind: "code_denied", name: "Read", text: denied }).detail).toMatch(/^cat x+ — чтение вне копии запрещено: y+…$/);
    const bash = cut({ run: "r1", summary: 'grep -rn "' + 'a\\"'.repeat(120) + '"' });
    expect(describeEntry({ kind: "code_tool", name: "Bash", text: bash }).title).toMatch(/^Команда: grep -rn "a\\"/);
    expect(salvage('{"run": "r1", "project": "jar')).toEqual({ run: "r1", project: "jar…" });
    expect(salvage('{"a": 1, "b": true, "c": null, "d": "x\\u04')).toEqual({ a: 1, b: true, c: null, d: "x…" });
    expect(salvage('{"cost_usd": 0.4')).toBeNull(); // оборванное число не выдумываем
    expect(salvage("не json")).toBeNull();
  });
});

describe("avatar character", () => {
  const t0 = 1_000_000;
  it("follows a voice turn: listening → thinking → speaking → idle with subtitles", () => {
    let s = avatarInitial();
    s = avatarReduce(s, { state: "listening" }, t0);
    expect(s.mood).toBe("listening");
    s = avatarReduce(s, { state: "thinking", user: "который час" }, t0 + 1000);
    expect([s.mood, s.user, s.reply]).toEqual(["thinking", "который час", ""]);
    s = avatarReduce(s, { state: "speaking", text: "Сейчас" }, t0 + 1500);
    s = avatarReduce(s, { state: "speaking", text: "двадцать два часа." }, t0 + 1600);
    expect([s.mood, s.reply]).toEqual(["speaking", "Сейчас двадцать два часа."]);
    s = avatarReduce(s, { state: "idle", after: 2.5 }, t0 + 2000);
    expect(avatarSettle(s, t0 + 3000).mood).toBe("speaking"); // звук ещё играет
    expect(avatarSettle(s, t0 + 4600).mood).toBe("idle");
    expect(subtitlesVisible(avatarSettle(s, t0 + 4600), t0 + 6000)).toBe(true); // субтитры ещё висят
    expect(subtitlesVisible(avatarSettle(s, t0 + 4600), t0 + 4600 + SUBTITLES_MS + 1)).toBe(false);
  });
  it("counts microphones, forgets a lost turn and shows errors briefly", () => {
    let s = avatarReduce(avatarInitial(), { state: "mics", mics: 1 }, t0);
    expect(s.mics).toBe(1);
    s = avatarReduce(s, { state: "thinking", user: "?" }, t0);
    expect(avatarSettle(s, t0 + 61_000).mood).toBe("idle"); // событие «готово» потерялось — не думать вечно
    s = avatarReduce(s, { state: "error", text: "STT недоступен" }, t0);
    expect([s.mood, s.reply]).toEqual(["error", "STT недоступен"]);
    expect(avatarSettle(s, t0 + 5000).mood).toBe("idle");
    expect(avatarReduce(s, { state: "что-то новое" }, t0)).toBe(s); // незнакомое событие ничего не меняет
    expect(avatarCaption("thinking")).toBe("Думаю…");
  });
  it("blinks now and then and opens the mouth by loudness", () => {
    const blinks = Array.from({ length: 1000 }, (_, i) => blinkAt(i * 47)).filter(Boolean).length;
    expect(blinks).toBeGreaterThan(0);
    expect(blinks).toBeLessThan(100);
    expect(rms([])).toBe(0);
    expect(rms(new Array(100).fill(0))).toBe(0);
    expect(rms(new Array(100).fill(0.2))).toBeCloseTo(0.8);
    expect(rms(new Array(100).fill(1))).toBe(1);
  });
});

describe("readable errors and the error log", () => {
  const err = (name: string, message = "x") => Object.assign(new Error(message), { name });
  it("explains microphone and network failures in plain words", () => {
    const app = { tauri: true, secure: true };
    const web = { tauri: false, secure: true };
    expect(humanize(err("NotAllowedError", "The request is not allowed by the user agent or the platform"), app)).toMatch(/Перезапустите Jarvis/);
    expect(humanize(err("NotAllowedError"), web)).toMatch(/Разрешите его для этого сайта/);
    expect(humanize(err("NotFoundError"), app)).toMatch(/Микрофон не найден/);
    expect(humanize(err("NotReadableError"), app)).toMatch(/занят другой программой/);
    expect(humanize(new TypeError("Failed to fetch"), app)).toMatch(/Нет связи с ядром/);
    expect(humanize(new TypeError("navigator.mediaDevices is undefined, getUserMedia"), { tauri: false, secure: false })).toMatch(/HTTPS/);
    expect(humanize("уже понятный текст", app)).toBe("уже понятный текст");
    expect(humanize(null, app)).toBe("Что-то пошло не так.");
  });
  it("sends reports once per burst, queues them offline and flushes later", async () => {
    const sent: unknown[] = [];
    let online = false;
    const store = new Map<string, string>();
    const storage = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v), removeItem: (k: string) => void store.delete(k) };
    let now = 0;
    const log = new ErrorLog(async (e) => {
      if (!online) throw new Error("offline");
      sent.push(e);
    }, storage, () => ({ role: "owner" }), () => now);
    await log.report(toReport("microphone", err("NotAllowedError")));
    await log.report(toReport("microphone", err("NotAllowedError"))); // та же ошибка сразу — не дублируем
    expect([sent.length, log.pending()]).toEqual([0, 1]);
    online = true;
    await log.flush();
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({ role: "owner", where: "microphone", name: "NotAllowedError", level: "error" });
    now += 11_000;
    await log.report(toReport("microphone", err("NotAllowedError")));
    expect([sent.length, log.pending()]).toEqual([2, 0]);
  });
  it("never throws, even without storage", async () => {
    const log = new ErrorLog(async () => {
      throw new Error("нет связи");
    }, null);
    await expect(log.report(toReport("x", "y"))).resolves.toBeUndefined();
    await expect(log.flush()).resolves.toBeUndefined();
  });
});

describe("hands-free conversation", () => {
  const tone = (amp: number, n = FRAME) => {
    const f = new Int16Array(n);
    for (let i = 0; i < n; i++) f[i] = Math.round(Math.sin(i / 3) * amp * 32767);
    return f;
  };
  const silence = () => new Int16Array(FRAME);
  const run = (ep: Endpointer, frames: Int16Array[]) => frames.map((f) => ep.feed(f)).filter(Boolean);

  it("finds where a phrase starts and ends by the pause, keeping a bit before it", () => {
    const ep = new Endpointer(PASSIVE);
    const events = run(ep, [...Array(25).fill(silence()), ...Array(40).fill(tone(0.2)), ...Array(40).fill(silence())]);
    expect(events.map((e) => e!.type)).toEqual(["start", "end"]);
    const end = events[1] as { pcm: Int16Array; ms: number };
    expect(end.ms).toBeGreaterThan(800); // речь + захват до начала + 200 мс хвоста
    expect(end.ms).toBeLessThan(1400);
  });
  it("ignores clicks and adapts to steady background noise", () => {
    const ep = new Endpointer(PASSIVE);
    expect(run(ep, [...Array(3).fill(tone(0.3)), ...Array(40).fill(silence())]).map((e) => e!.type)).toEqual(["start", "drop"]);
    const noisy = new Endpointer(PASSIVE);
    expect(run(noisy, Array(300).fill(tone(0.01)))).toEqual([]); // ровный гул вентилятора — не речь
    expect(run(noisy, [...Array(30).fill(tone(0.2)), ...Array(40).fill(tone(0.01))]).map((e) => e!.type)).toEqual(["start", "end"]);
  });
  it("cuts a phrase that never ends", () => {
    const ep = new Endpointer({ ...PASSIVE, maxMs: 1000 });
    const events = run(ep, Array(80).fill(tone(0.2)));
    expect(events.slice(0, 2).map((e) => e!.type)).toEqual(["start", "end"]); // дальше речь идёт — начнётся новая фраза
    expect((events[1] as { ms: number }).ms).toBeLessThanOrEqual(1000);
  });
  it("turns any sample rate into 20 ms frames at 16 kHz", () => {
    const fr = new Framer(48000);
    const frames = [...fr.push(new Float32Array(960 * 2)), ...fr.push(new Float32Array(500))];
    expect(frames.every((f) => f.length === FRAME)).toBe(true);
    expect(frames.length).toBe(Math.floor((960 * 2 + 500) / 3 / FRAME));
  });

  function rig() {
    const log: string[] = [];
    let playing = false;
    const hf = new HandsFree({
      sendPassive: () => log.push("passive"),
      sendCommand: () => log.push("command"),
      playing: () => playing,
      chime: () => log.push("chime"),
    });
    const say = (t: number) => {
      for (let i = 0; i < 30; i++) hf.feed(tone(0.2), t + i * 20);
      for (let i = 0; i < 50; i++) hf.feed(silence(), t + 600 + i * 20);
    };
    return { hf, log, say, setPlaying: (p: boolean) => (playing = p) };
  }

  it("waits for the name, beeps, takes the command and listens on after the answer", () => {
    const { hf, log, say, setPlaying } = rig();
    hf.start();
    say(0);
    expect([hf.mode, log]).toEqual(["checking", ["passive"]]);
    hf.wake(2000); // прозвучало только «Клод»
    expect([hf.mode, log[log.length - 1]]).toEqual(["command", "chime"]);
    say(2100); // «включи свет»
    expect([hf.mode, log[log.length - 1]]).toEqual(["answering", "command"]);
    setPlaying(true);
    hf.done(true, 4000);
    hf.tick(4500);
    expect(hf.mode).toBe("answering"); // ответ ещё звучит — микрофон не слушаем
    setPlaying(false);
    hf.tick(5000);
    expect(hf.mode).toBe("followup"); // можно продолжить без имени
    hf.tick(5000 + FOLLOWUP_MS + 1);
    expect(hf.mode).toBe("passive");
  });
  it("answers a name and command said together, and ignores speech without the name", () => {
    const { hf, log, say } = rig();
    hf.start();
    say(0);
    hf.ignored(1500); // разговор не с ассистентом
    expect(hf.mode).toBe("passive");
    say(2000);
    hf.transcript(true, 3000); // «Клод, который час?» одной фразой
    expect(hf.mode).toBe("answering");
    hf.done(false, 3500); // клиент не должен слушать продолжение (музыка)
    hf.tick(4000);
    expect(hf.mode).toBe("passive");
    expect(log.filter((x) => x === "passive")).toHaveLength(2);
  });
  it("does not lose a phrase said while the previous one is being checked, and gives up waiting for a command", () => {
    const { hf, log, say } = rig();
    hf.start();
    say(0);
    say(1500); // вторая фраза, пока ядро проверяет первую
    expect(log).toEqual(["passive"]);
    hf.ignored(3000);
    expect([hf.mode, log]).toEqual(["checking", ["passive", "passive"]]); // отправлена следом
    hf.wake(3500);
    hf.tick(3500 + COMMAND_WAIT_MS + 1); // позвали и замолчали
    expect(hf.mode).toBe("passive");
    hf.error(9000);
    expect(hf.mode).toBe("passive");
    hf.stop();
    say(10000);
    expect(hf.mode).toBe("off");
  });
});

describe("исправления после разбора 24.11", () => {
  it("ошибки ядра — понятным текстом, а не [object Object]", () => {
    const v = JSON.stringify({ detail: [{ loc: ["body", "name"], msg: "Field required", type: "missing" }] });
    expect(errorText(422, v)).toBe("Ядро не приняло запрос: Field required.");
    expect(errorText(500, "Internal Server Error")).toBe("Ядро не справилось с запросом (ошибка 500). Подробности — в журнале ядра.");
    expect(errorText(403, JSON.stringify({ detail: "Этот сценарий запускает только владелец" }))).toBe("Этот сценарий запускает только владелец");
    expect(errorText(401, "")).toBe("Неверный токен");
    expect(errorText(409, "")).toBe("Ошибка 409");
  });

  it("после долгого фона связь переоткрывается, после короткого — нет", () => {
    const opened: string[] = [];
    class FakeWs {
      onopen?: () => void;
      onclose?: (e: { code: number }) => void;
      onmessage?: unknown;
      constructor(url: string) {
        opened.push(url);
      }
      close() {
        this.onclose?.({ code: 1000 });
      }
    }
    const real = globalThis.WebSocket;
    (globalThis as { WebSocket: unknown }).WebSocket = FakeWs;
    try {
      const r = new Reconnecting(() => "ws://x/events/ws", () => {}, () => {});
      expect(r.resumed(ASLEEP_MS)).toBe(false); // ещё не запущено
      r.start();
      expect(r.resumed(5_000)).toBe(false);
      expect(r.resumed(ASLEEP_MS + 1)).toBe(true);
      expect(opened).toHaveLength(2);
      r.stop();
    } finally {
      (globalThis as { WebSocket: unknown }).WebSocket = real;
    }
  });
});

describe("приглашение ссылкой", () => {
  it("ссылка ведёт на приложение ядра, код возвращается из неё", async () => {
    const { inviteBase, inviteLink, joinCode } = await import("./invite");
    expect(inviteBase("http://127.0.0.1:8000")).toBe(""); // с телефона такой адрес не открыть
    expect(inviteBase("https://pc.tail.ts.net/")).toBe("https://pc.tail.ts.net");
    expect(inviteBase("http://127.0.0.1:8000", "https://pc.tail.ts.net")).toBe("https://pc.tail.ts.net");
    const link = inviteLink("https://pc.tail.ts.net", "ABCD-EFGH");
    expect(link).toBe("https://pc.tail.ts.net/app/#join=ABCD-EFGH");
    expect(joinCode(new URL(link).hash)).toBe("ABCD-EFGH");
    expect(joinCode("#join=abcd-efgh")).toBe("ABCD-EFGH");
    expect(joinCode("#quick")).toBe("");
    expect(joinCode("#join=<script>")).toBe("");
  });
});

describe("окно персонажа", () => {
  it("частые кадры — только пока звучит ответ; моргание не пропускается", async () => {
    const { blinkAt, frameDelay } = await import("./avatar");
    expect(frameDelay(true)).toBe(0);
    const step = frameDelay(false);
    expect(step).toBeGreaterThan(0);
    // за любое моргание (140 мс) хотя бы один кадр его застаёт
    for (let start = 0; start < 4700; start += 7) {
      const ticks = Array.from({ length: 60 }, (_, i) => start + i * step);
      expect(ticks.some((t) => blinkAt(t))).toBe(true);
    }
  });
});

describe("разделы на телефоне", () => {
  it("внизу четыре главных и «Ещё», на широком экране — все", async () => {
    const { splitTabs } = await import("./nav");
    const all = ["chat", "home", "features", "tasks", "scenarios", "projects", "settings"].map((id) => ({ id }));
    const phone = splitTabs(all, true);
    expect(phone.shown.map((t) => t.id)).toEqual(["chat", "home", "tasks", "scenarios"]);
    expect(phone.more.map((t) => t.id)).toEqual(["features", "projects", "settings"]);
    expect(splitTabs(all, false).more).toEqual([]);
    const resident = ["home", "scenarios", "settings"].map((id) => ({ id }));
    expect(splitTabs(resident, true).more).toEqual([]); // жильцу «Ещё» не нужно
  });
});

describe("название, комната и имена для голоса", () => {
  const lamp = { name: "Торшер", area_id: "living", renamed: true, aliases: ["лампа у дивана"] };
  const rooms = [
    { id: "living", name: "Гостиная" },
    { id: "kitchen", name: "Кухня" },
  ];

  it("имя для голоса: пробелы схлопнуты, повтор и имя устройства — без запроса к ядру", async () => {
    const { aliasProblem, tidy } = await import("./names");
    expect(tidy("  свет   у  дивана ")).toBe("свет у дивана");
    expect(aliasProblem("", lamp)).toBe("");
    expect(aliasProblem("ночник", lamp)).toBe("");
    expect(aliasProblem("  Лампа   у дивана ", lamp)).toMatch(/уже есть/);
    expect(aliasProblem("торшер", lamp)).toMatch(/уже называется/);
    expect(aliasProblem("я".repeat(61), lamp)).toMatch(/60/);
  });

  it("одно имя для голоса — не на два устройства в одной комнате; в разных комнатах можно", async () => {
    const { aliasProblem, settingsPatch, takenBy } = await import("./names");
    const me = { entity_id: "light.lamp", name: "Лампа", aliases: [], area_id: "living", exposed: true, renamed: true };
    const items = [
      me,
      { entity_id: "light.wall", name: "Ночник", aliases: ["бра"], area_id: "living", exposed: true },
      { entity_id: "light.top", name: "Свет", aliases: [], area_id: "kitchen", exposed: true },
      { entity_id: "light.spare", name: "Торшер", aliases: [], area_id: "living", exposed: false },
    ];
    expect(aliasProblem(" БРА ", me, items)).toMatch(/так уже зовут «Ночник» в этой комнате/);
    expect(aliasProblem("ночник", me, items)).toMatch(/Ночник/);
    expect(aliasProblem("свет", me, items)).toBe(""); // «Свет» — на кухне
    expect(aliasProblem("торшер", me, items)).toBe(""); // скрыт от ассистента
    expect(takenBy(["Лампа"], "living", "light.lamp", items)).toBe(""); // себя не считаем
    const form = { name: "Лампа", room: "living", newRoom: "" };
    expect(settingsPatch(me, { ...form, name: "ночник" }, rooms, items).error).toMatch(/Ночник/);
    expect(settingsPatch(me, { ...form, name: "свет", room: "kitchen" }, rooms, items).error).toMatch(/«Свет»/);
    expect(settingsPatch(me, { ...form, name: "свет" }, rooms, items).error).toBe("");
    expect(settingsPatch(me, { ...form, room: "__new__", newRoom: "Кабинет", name: "Ночник" }, rooms, items).error).toBe("");
  });

  it("имён для голоса не больше десяти — и сказано почему, даже при пустом поле", async () => {
    const { aliasProblem, ALIAS_MAX } = await import("./names");
    const full = { name: "Лампа", aliases: Array.from({ length: ALIAS_MAX }, (_, i) => `имя ${i}`) };
    expect(aliasProblem("", full)).toMatch(/больше нельзя/);
    expect(aliasProblem("новое", full)).toMatch(/больше нельзя/);
  });

  it("в запрос — только изменённое; без изменений — пусто", async () => {
    const { settingsPatch } = await import("./names");
    expect(settingsPatch(lamp, { name: " Торшер ", room: "living", newRoom: "" }, rooms).patch).toEqual({});
    expect(settingsPatch(lamp, { name: "Большой  торшер", room: "living", newRoom: "" }, rooms).patch).toEqual({ name: "Большой торшер" });
    expect(settingsPatch(lamp, { name: "Торшер", room: "kitchen", newRoom: "" }, rooms).patch).toEqual({ area_id: "kitchen" });
    expect(settingsPatch(lamp, { name: "Торшер", room: "", newRoom: "" }, rooms).patch).toEqual({ area_id: "" });
    // лишние пробелы в имени производителя — не правка
    expect(settingsPatch({ ...lamp, name: "Лампа  Xiaomi" }, { name: "Лампа  Xiaomi", room: "living", newRoom: "" }, rooms).patch).toEqual({});
  });

  it("новая комната обязательна; существующая по имени — перенос в неё, а не вторая такая же", async () => {
    const { NEW_ROOM, settingsPatch } = await import("./names");
    const empty = settingsPatch(lamp, { name: "Торшер", room: NEW_ROOM, newRoom: "  " }, rooms);
    expect(empty.error).toMatch(/новой комнаты/);
    expect(settingsPatch(lamp, { name: "Торшер", room: NEW_ROOM, newRoom: " Балкон " }, rooms).patch).toEqual({ new_area: "Балкон" });
    const known = settingsPatch(lamp, { name: "Торшер", room: NEW_ROOM, newRoom: "кухня" }, rooms);
    expect(known.patch).toEqual({ area_id: "kitchen" });
    expect(known.hint).toMatch(/уже есть/);
    expect(settingsPatch(lamp, { name: "Торшер", room: NEW_ROOM, newRoom: "гостиная" }, rooms).patch).toEqual({});
  });

  it("пустое название: своё — сбрасывается к названию производителя, иначе просим вписать", async () => {
    const { settingsPatch } = await import("./names");
    const reset = settingsPatch(lamp, { name: "   ", room: "living", newRoom: "" }, rooms);
    expect(reset.patch).toEqual({ name: "" });
    expect(reset.hint).toMatch(/производителя/);
    const stock = settingsPatch({ ...lamp, renamed: false }, { name: "", room: "kitchen", newRoom: "" }, rooms);
    expect(stock.error).toMatch(/Впишите название/);
  });

  it("отказ ядра читается по-человечески", async () => {
    const { readable } = await import("./names");
    expect(readable("имён для голоса — не больше десяти")).toBe("Имён для голоса — не больше десяти.");
    expect(readable("Ядро не приняло запрос: неверные данные.")).toBe("Ядро не приняло запрос: неверные данные.");
    expect(readable("  ")).toBe("");
  });
});

describe("фокус в карточке после действия", () => {
  it("нажатая кнопка стала неактивной или исчезла — фокус на поле или на карточку, а не на страницу", async () => {
    const { keepFocus } = await import("./sheet");
    const body = {};
    const g = globalThis as { document?: unknown };
    const had = g.document;
    let focused = "";
    const el = (name: string, extra: Record<string, unknown> = {}) => ({ isConnected: true, focus: () => (focused = name), ...extra });
    const field = el("field");
    const sheet = { ...el("sheet"), contains: (x: unknown) => x === field };
    try {
      g.document = { body, activeElement: el("save", { disabled: true }) };
      keepFocus(sheet as unknown as HTMLElement, field as unknown as HTMLElement);
      expect(focused).toBe("field");
      focused = "";
      g.document = { body, activeElement: body }; // ✕ у убранного имени исчез
      keepFocus(sheet as unknown as HTMLElement, el("outside") as unknown as HTMLElement);
      expect(focused).toBe("sheet");
      focused = "";
      g.document = { body, activeElement: el("phrase") }; // фокус на месте — не трогаем
      keepFocus(sheet as unknown as HTMLElement, field as unknown as HTMLElement);
      expect(focused).toBe("");
    } finally {
      g.document = had;
    }
  });
});

describe("light theme and markdown", () => {
  it("keeps light palette WCAG AA readable and switches themes", async () => {
    const { applyTheme } = await import("./tokens");
    const c = tokens.light;
    for (const surface of [c.bg, c.surface, c["surface-2"]]) {
      expect(contrast(c.text, surface)).toBeGreaterThanOrEqual(4.5);
      expect(contrast(c.muted, surface)).toBeGreaterThanOrEqual(4.5);
      for (const semantic of [c.light, c.cool, c.heat, c.ok, c.danger, c.ai]) {
        expect(contrast(semantic, surface)).toBeGreaterThanOrEqual(3);
      }
    }
    expect(contrast(c["accent-text"], c.accent)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(c["mine-text"], c.mine)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(c.bg, c.danger)).toBeGreaterThanOrEqual(4.5);

    const set: Record<string, string> = {};
    const dataset: Record<string, string> = {};
    expect(applyTheme({ style: { setProperty: (k, v) => (set[k] = v) }, dataset: dataset as DOMStringMap }, "auto", true)).toBe("light");
    expect(set["--bg"]).toBe(c.bg);
    expect(dataset.theme).toBe("light");
  });

  it("parses markdown blocks and inline tokens safely without allowing javascript: links", async () => {
    const { dayLabel, parseBlocks, parseInline } = await import("./markdown");
    const blocks = parseBlocks("# Заголовок\n\nТекст **важно** и `x = 1`\n\n- раз\n- два\n\n```python\nprint(1)\n```");
    expect(blocks.map((b) => b.kind)).toEqual(["heading", "paragraph", "list", "code"]);
    expect(blocks[3]).toEqual({ kind: "code", lang: "python", code: "print(1)" });

    const inl = parseInline("Сайт [пример](https://example.com) и [плохо](javascript:alert(1))");
    expect(inl.some((i) => i.kind === "link" && i.url === "https://example.com")).toBe(true);
    expect(inl.some((i) => i.kind === "link" && i.url.startsWith("javascript:"))).toBe(false);

    const base = new Date(2026, 10, 29, 14, 0, 0).getTime();
    expect(dayLabel(base / 1000, base)).toBe("Сегодня");
    expect(dayLabel((base - 86_400_000) / 1000, base)).toBe("Вчера");
  });

  it("formats Android TV remote tiles and journal entries", () => {
    const tvTile: HomeItem = {
      entity_id: "remote.tv", domain: "remote", kind: "", name: "Xiaomi TV", device: "TV", area: "Зал",
      control: true, available: true, exposed: true, secondary: false, state: "on", on: true, unit: "",
      tv: true, activity: "Кинопоиск",
    };
    expect(iconOf(tvTile)).toBe("📺");
    expect(tone(tvTile)).toBe("ai");
    expect(pillOf(tvTile)).toBe("media");
    expect(tileState(tvTile)).toBe("Кинопоиск");
    expect(stateText(tvTile)).toBe("включено · Кинопоиск");
    expect(describeEntry({ kind: "tool", name: "home_tv_app", text: '{"entity_id":"remote.tv","app":"YouTube"}' }, () => "Телевизор").title)
      .toBe("Телевизор — открыть «YouTube»");
  });

  it("authenticates WebSockets via first message without leaking token in URL", async () => {
    const { wsBareUrl } = await import("./config");
    expect(wsBareUrl({ server: "https://pc.ts.net/", token: "secret" }, "/events/ws")).toBe("wss://pc.ts.net/events/ws");

    const sock = new FakeSock();
    const v = new VoiceClient(() => "ws://x/voice/ws", {}, () => sock, () => "my-secret");
    const p = v.connect();
    sock.onopen?.({});
    expect(JSON.parse(sock.sent[0] as string)).toEqual({ type: "auth", token: "my-secret" });
    sock.emit({ type: "hello", tts: true, stt: true, sample_rate: 22050 });
    await p;

    expect(
      describeEntry({ kind: "alert", name: "webhook:leak", text: '{"message":"Протечка!","priority":5}' }).title,
    ).toBe("Протечка!");
    expect(
      describeEntry({ kind: "alert", name: "rule:open_too_long", text: '{"message":"Открыто уже 15 мин: Входная дверь.","priority":4}' }).detail,
    ).toBe("сторож дома");
    expect(describeEntry({ kind: "tool", name: "scenario_delete", text: '{"name":"Кино"}' }).title).toBe("Удалён сценарий: Кино");
    expect(describeEntry({ kind: "tool", name: "mode_set", text: '{"mode":"focus"}' }).title).toBe("Режим работы: Работаю");
    expect(describeEntry({ kind: "tool", name: "home_broadcast", text: '{"text":"Всем к столу!"}' }).title).toBe("Объявление дома: «Всем к столу!»");
    expect(describeEntry({ kind: "tool", name: "pc_browser_tabs", text: '{"action":"close","query":"youtube"}' }).title).toBe("Вкладки браузера: закрыть");
    expect(describeEntry({ kind: "tool", name: "pc_apps", text: '{"action":"launch","query":"телеграм"}' }).title).toBe("Приложения ПК: запуск");
    expect(describeEntry({ kind: "tool", name: "pc_services", text: '{"action":"restart","unit":"jarvis-stt"}' }).title).toBe("Служба jarvis-stt: restart");
    expect(describeEntry({ kind: "tool", name: "pc_terminal_search", text: '{"kind":"ports","query":"8000"}' }).title).toBe("Поиск в терминале (ports)");
  });

  it("generates valid QR matrices and SVG paths for invite links", async () => {
    const { qrMatrix, qrSvg } = await import("./qr");
    const short = qrMatrix("https://pc.ts.net/app/#code=123456");
    expect(short).not.toBeNull();
    expect(short!.length).toBeGreaterThanOrEqual(25);
    expect(short!.length).toBe(short![0].length);
    // Верхний левый finder pattern 7×7 (рамка чёрная, центр 3×3 чёрный, кольцо внутри белое)
    expect(short![0][0]).toBe(true);
    expect(short![0][6]).toBe(true);
    expect(short![1][1]).toBe(false);
    expect(short![3][3]).toBe(true);
    const svg = qrSvg("https://my-home.tail12345.ts.net/app/#server=https%3A%2F%2Fmy-home.tail12345.ts.net&code=987654");
    expect(svg).not.toBeNull();
    expect(svg!.path.length).toBeGreaterThan(200);
    expect(qrMatrix("x".repeat(400))).toBeNull();
  });

  it("supports HandsFree barge-in and VoiceClient room tagging", async () => {
    const barged: number[] = [];
    const hf = new HandsFree({
      sendPassive: () => {},
      sendCommand: () => {},
      sendBarge: (pcm) => barged.push(pcm.length),
      playing: () => true,
      chime: () => {},
    });
    hf.start();
    hf.busy(100);
    expect(hf.mode).toBe("answering");
    const loud = new Int16Array(320).fill(8000);
    const quiet = new Int16Array(320);
    for (let i = 0; i < 30; i++) hf.feed(loud, 200 + i * 20);
    for (let i = 0; i < 50; i++) hf.feed(quiet, 800 + i * 20);
    expect(barged.length).toBe(1);
    hf.barged(true, "хватит", 2000);
    expect(hf.mode).toBe("passive");

    const sock = new FakeSock();
    let gotBarge: { command: string; stop: boolean } | null = null;
    const v = new VoiceClient(
      () => "ws://x/voice/ws",
      { barge: (info) => (gotBarge = { command: info.command, stop: info.stop }) },
      () => sock,
      () => "tok",
      () => "Гостиная",
    );
    const p = v.connect();
    sock.onopen?.({});
    sock.emit({ type: "hello", tts: true, stt: true, sample_rate: 48000, barge: true });
    await p;
    expect(JSON.parse(sock.sent[1] as string)).toEqual({ type: "room", room: "Гостиная" });
    await v.sendText("расскажи сказку");
    sock.emit({ type: "barge", turn: 1, text: "клод хватит", command: "хватит", stop: true });
    expect(gotBarge).toEqual({ command: "хватит", stop: true });
  });
});

import { pairCode, pairLink } from "./invite";
describe("вход наоборот (QR на телевизоре)", () => {
  it("код из QR и набранный руками", () => {
    const link = pairLink("https://core.example/", "ABCD-EFGH");
    expect(link).toBe("https://core.example/app/#pair=ABCD-EFGH");
    expect(pairCode(link)).toBe("ABCD-EFGH");
    expect(pairCode("abcd efgh")).toBe("ABCD-EFGH");
    expect(pairCode("https://core.example/app/#join=ABCD-EFGH")).toBe("");
  });
});

describe("camera history filters", () => {
  const ev = (start: number, labels: string[] = [], who: string[] = []) =>
    ({ id: String(start), camera: "c", start, end: start + 5, peak: 0.1, thumb: true, note: "", labels, who });
  it("tells people, animals, vehicles and plain motion apart", () => {
    expect(kindOf(ev(1, ["2 человека", "машина"]))).toBe("people");
    expect(kindOf(ev(1, [], ["Мама"]))).toBe("people");
    expect(kindOf(ev(1, ["кошка"]))).toBe("animals");
    expect(kindOf(ev(1, ["автобус ×2"]))).toBe("vehicles");
    expect(kindOf(ev(1))).toBe("motion");
  });
  it("groups by hour, newest first", () => {
    const t = new Date(2026, 11, 2, 18, 5).getTime() / 1000;
    const groups = byHour([ev(t), ev(t + 3600), ev(t + 60)]);
    expect(groups.map(([h, list]) => [h, list.length])).toEqual([["19:00", 1], ["18:00", 2]]);
  });
});

describe("camera shots in chat", () => {
  it("turns [[cam:ID]] lines into image blocks", async () => {
    const { parseBlocks } = await import("./markdown");
    const b = parseBlocks("Вот кадры:\n[[cam:1796218438-40db]] Улица · 18:33\n- [[cam:1796218415-e775]]\nГотово");
    expect(b.map((x) => x.kind)).toEqual(["paragraph", "cam", "cam", "paragraph"]);
    expect(b[1]).toEqual({ kind: "cam", id: "1796218438-40db", caption: "Улица · 18:33" });
  });
});

describe("unreachable core", () => {
  it("hints at Tailscale for tailnet addresses", async () => {
    const { unreachable } = await import("./api");
    expect(unreachable("https://hatboy-linux.tail0cf17.ts.net")).toMatch(/Tailscale на этом устройстве/);
    expect(unreachable("http://192.168.0.37:8010")).toBe("Сервер недоступен: http://192.168.0.37:8010");
  });
});

import { streamUrl } from "./musicOut";
describe("музыка на устройстве", () => {
  it("поток трека — через ядро по одноразовому ключу", () => {
    expect(streamUrl("https://core.ts.net/", "a b")).toBe("https://core.ts.net/music/tv/a%20b");
  });
});

import { probeLan } from "./lan";
import { base as coreBase } from "./config";
describe("ядро дома — напрямую", () => {
  it("запросы идут на домашний адрес, если он проверен", () => {
    expect(coreBase({ server: "https://pc.ts.net/", token: "t" })).toBe("https://pc.ts.net");
    expect(coreBase({ server: "https://pc.ts.net/", token: "t", lan: "http://192.168.0.37:8010" })).toBe("http://192.168.0.37:8010");
  });
  it("проверка: только домашние адреса и быстрый ответ", async () => {
    const ok = (async () => new Response("{}")) as unknown as typeof fetch;
    const never = ((_u: string, init: RequestInit) => new Promise((_, no) => init.signal?.addEventListener("abort", () => no(new Error("abort"))))) as unknown as typeof fetch;
    expect(await probeLan("http://192.168.0.37:8010", 50, ok)).toBe(true);
    expect(await probeLan("http://192.168.0.37:8010", 20, never)).toBe(false);
    expect(await probeLan("https://evil.example.com", 50, ok)).toBe(false);   // чужой адрес не берём
  });
});

import { goBack } from "./back";
describe("кнопка «Назад»", () => {
  it("сначала закрывает окно, потом ведёт в «Чат», потом отдаёт выход системе", () => {
    let tab = "cameras";
    let closed = 0;
    const shown = { getClientRects: () => [1] };
    const closeBtn = { click: () => closed++ };
    let modals: unknown[] = [{ ...shown, querySelector: () => closeBtn, click: () => undefined }];
    const doc = { querySelectorAll: (sel: string) => (sel.includes("aria-modal") ? modals : []) } as unknown as Document;
    const opts = { tab: () => tab, home: () => (tab = "chat") };
    expect(goBack(opts, doc)).toBe(true);
    expect(closed).toBe(1);
    modals = [];
    expect(goBack(opts, doc)).toBe(true);
    expect(tab).toBe("chat");
    expect(goBack(opts, doc)).toBe(false);
  });
});
