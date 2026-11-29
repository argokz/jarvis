#!/usr/bin/env bash
# Автоматическая подготовка моста вкладок браузера для Jarvis:
# записывает адрес ядра и JARVIS_API_TOKEN в extensions/jarvis-tabs/local_conn.json (права 600, в .gitignore),
# благодаря чему расширение подключается к Jarvis само сразу после добавления папки в chrome://extensions.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ext="$root/extensions/jarvis-tabs"

"$root/.venv/bin/python" - "$root" <<'PY'
import json, os, pathlib, sys
from urllib.parse import urlsplit
from dotenv import dotenv_values

root = pathlib.Path(sys.argv[1])
vals = dotenv_values(root / ".env")
token = (vals.get("JARVIS_API_TOKEN") or "").strip()
if not token:
    raise SystemExit("В .env не задан JARVIS_API_TOKEN")

server = (vals.get("JARVIS_APP_SERVER") or "").strip().rstrip("/")
if not server:
    vurl = (vals.get("JARVIS_VOICE_URL") or "").strip()
    if "://" in vurl:
        p = urlsplit(vurl)
        scheme = "https" if p.scheme == "wss" else "http"
        server = f"{scheme}://{p.netloc}"
    else:
        server = "http://127.0.0.1:8000"

cfg_file = root / "extensions" / "jarvis-tabs" / "local_conn.json"
fd = os.open(cfg_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    json.dump({"server": server, "token": token}, f, indent=2)
os.chmod(cfg_file, 0o600)
print(f"Готово: {cfg_file} настроен на {server}")
PY

# Копируем путь к папке расширения в буфер обмена (Wayland / X11), чтобы вставить его в диалоге по Ctrl+V
if command -v wl-copy >/dev/null 2>&1; then
  printf '%s' "$ext" | wl-copy 2>/dev/null || true
elif command -v xclip >/dev/null 2>&1; then
  printf '%s' "$ext" | xclip -selection clipboard 2>/dev/null || true
fi
