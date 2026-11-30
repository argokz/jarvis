/**
 * Фоновый воркер моста вкладок Jarvis.
 * Держит локальное WebSocket-соединение с ядром Jarvis (/browser/ws), авторизуется первым сообщением
 * {type: "auth", token} и выполняет команды open / close / activate / reload без доступа к содержимому страниц.
 */
let ws = null;
let reconnectTimer = null;

function toWsUrl(server) {
  const base = (server || "http://127.0.0.1:8000").trim().replace(/\/+$/, "");
  const u = new URL("/browser/ws", base + "/");
  u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
  return u.toString();
}

async function sendTabs() {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  const tabs = await chrome.tabs.query({});
  ws.send(
    JSON.stringify({
      type: "tabs",
      tabs: tabs.map((t) => ({
        id: t.id,
        windowId: t.windowId,
        title: t.title || "",
        url: t.url || "",
        active: !!t.active,
        audible: !!t.audible,
        pinned: !!t.pinned,
      })),
    }),
  );
}

async function handleCommand(msg) {
  const { id, action } = msg;
  try {
    let data = null;
    if (action === "sync") {
      await sendTabs();
      data = { synced: true };
    } else if (action === "open") {
      const created = await chrome.tabs.create({ url: msg.url, active: true });
      data = { id: created.id, title: created.title || "", url: created.url || msg.url };
      await sendTabs();
    } else if (action === "close") {
      const ids = Array.isArray(msg.tab_ids) ? msg.tab_ids.map(Number).filter(Number.isFinite) : [];
      if (ids.length) await chrome.tabs.remove(ids);
      data = { closed: ids.length };
      await sendTabs();
    } else if (action === "activate") {
      const tid = Number(msg.tab_id);
      const updated = await chrome.tabs.update(tid, { active: true });
      if (updated?.windowId) await chrome.windows.update(updated.windowId, { focused: true });
      data = { id: tid };
      await sendTabs();
    } else if (action === "reload") {
      const tid = Number(msg.tab_id);
      await chrome.tabs.reload(tid);
      data = { id: tid };
    } else if (action === "read") {
      let tid = Number(msg.tab_id);
      if (!Number.isFinite(tid) || tid <= 0) {
        const active = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        tid = active[0]?.id ?? 0;
      }
      if (!tid) throw new Error("Активная вкладка не найдена");
      const tab = await chrome.tabs.get(tid);
      const url = tab.url || "";
      if (!/^https?:/i.test(url)) {
        data = { id: tid, title: tab.title || "", url, text: "" };
      } else {
        const res = await chrome.scripting.executeScript({
          target: { tabId: tid },
          func: () => {
            const sel = String(window.getSelection?.() || "").trim();
            const raw = String(document.body?.innerText || "").replace(/\n{3,}/g, "\n\n").trim();
            return {
              title: document.title || "",
              url: location.href,
              selection: sel.slice(0, 4000),
              text: raw.slice(0, 12000),
            };
          },
        });
        const extracted = res?.[0]?.result || {};
        data = {
          id: tid,
          title: extracted.title || tab.title || "",
          url: extracted.url || url,
          selection: extracted.selection || "",
          text: extracted.text || "",
        };
      }
    } else {
      throw new Error(`Неизвестная команда: ${action}`);
    }
    ws?.send(JSON.stringify({ type: "result", id, data }));
  } catch (err) {
    ws?.send(JSON.stringify({ type: "result", id, error: err instanceof Error ? err.message : String(err) }));
  }
}

async function loadBundledConfig() {
  try {
    const resp = await fetch(chrome.runtime.getURL("local_conn.json"), { cache: "no-store" });
    if (!resp.ok) return null;
    const data = await resp.json();
    if (data && typeof data.token === "string" && data.token.trim()) {
      const cfg = {
        server: (data.server || "http://127.0.0.1:8000").trim(),
        token: data.token.trim(),
      };
      await chrome.storage.local.set(cfg);
      return cfg;
    }
  } catch {
    /* файла нет — ручная настройка через popup */
  }
  return null;
}

async function connect() {
  clearTimeout(reconnectTimer);
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;

  let cfg = await chrome.storage.local.get(["server", "token"]);
  if (!cfg.token) {
    const bundled = await loadBundledConfig();
    if (bundled) cfg = bundled;
  }
  if (!cfg.token) {
    await chrome.storage.local.set({ status: "no_token" });
    return;
  }

  const sock = new WebSocket(toWsUrl(cfg.server));
  ws = sock;

  sock.onopen = () => {
    sock.send(JSON.stringify({ type: "auth", token: cfg.token }));
  };

  sock.onmessage = async (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === "hello") {
        await chrome.storage.local.set({ status: "online" });
        await sendTabs();
      } else if (msg.type === "cmd") {
        await handleCommand(msg);
      }
    } catch {
      /* игнорируем некорректный кадр */
    }
  };

  sock.onclose = async (ev) => {
    if (ws === sock) ws = null;
    if (ev.code === 4401) {
      const bundled = await loadBundledConfig();
      if (bundled && bundled.token !== cfg.token) {
        reconnectTimer = setTimeout(connect, 1000);
        return;
      }
    }
    await chrome.storage.local.set({ status: ev.code === 4401 ? "bad_token" : "offline" });
    if (ev.code !== 4401) {
      reconnectTimer = setTimeout(connect, 4000);
    }
  };

  sock.onerror = () => {};
}

let debounceTimer = null;
function scheduleSync() {
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(sendTabs, 200);
}

chrome.tabs.onCreated.addListener(scheduleSync);
chrome.tabs.onRemoved.addListener(scheduleSync);
chrome.tabs.onActivated.addListener(scheduleSync);
chrome.tabs.onUpdated.addListener((_id, info) => {
  if (info.status === "complete" || info.title || info.audible !== undefined) scheduleSync();
});

chrome.alarms.create("jarvis-keepalive", { periodInMinutes: 0.4 });
chrome.alarms.onAlarm.addListener(() => {
  if (!ws || ws.readyState !== WebSocket.OPEN) void connect();
  else ws.send(JSON.stringify({ type: "ping" }));
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "reconnect") {
    if (ws) {
      ws.close();
      ws = null;
    }
    connect().then(() => sendResponse({ ok: true }));
    return true;
  }
});

void connect();
