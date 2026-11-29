const serverEl = document.getElementById("server");
const tokenEl = document.getElementById("token");
const statusEl = document.getElementById("status");
const saveBtn = document.getElementById("save");

const LABELS = {
  online: ["🟢 На связи с ядром Jarvis", "ok"],
  offline: ["⚪ Ядро недоступно (переподключаюсь…)", ""],
  bad_token: ["🔴 Неверный токен", "err"],
  no_token: ["⚪ Вставьте строку подключения из Jarvis", ""],
};

function renderStatus(st) {
  const [txt, cls] = LABELS[st] || LABELS.offline;
  statusEl.textContent = txt;
  statusEl.className = `status ${cls}`;
}

function tryUnpackJson(raw) {
  const s = (raw || "").trim();
  if (!s.startsWith("{")) return false;
  try {
    const data = JSON.parse(s);
    if (data.server) serverEl.value = data.server;
    if (data.token) tokenEl.value = data.token;
    return true;
  } catch {
    return false;
  }
}

serverEl.addEventListener("input", () => tryUnpackJson(serverEl.value));
tokenEl.addEventListener("input", () => tryUnpackJson(tokenEl.value));

chrome.storage.local.get(["server", "token", "status"], (cfg) => {
  serverEl.value = cfg.server || "http://127.0.0.1:8000";
  tokenEl.value = cfg.token || "";
  renderStatus(cfg.status || "no_token");
});

chrome.storage.onChanged.addListener((changes) => {
  if (changes.status) renderStatus(changes.status.newValue);
});

saveBtn.addEventListener("click", async () => {
  tryUnpackJson(serverEl.value);
  tryUnpackJson(tokenEl.value);
  await chrome.storage.local.set({
    server: serverEl.value.trim() || "http://127.0.0.1:8000",
    token: tokenEl.value.trim(),
  });
  chrome.runtime.sendMessage({ type: "reconnect" }, () => {
    setTimeout(() => chrome.storage.local.get(["status"], (c) => renderStatus(c.status)), 500);
  });
});
