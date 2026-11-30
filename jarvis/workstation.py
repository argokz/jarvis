"""Управление рабочей станцией (ПК владельца):

1. Вкладки браузера (`pc_browser_tabs`):
   - Живой мост через браузерное расширение (`extensions/jarvis-tabs` → `/browser/ws`): список всех открытых
     вкладок, переключение на вкладку, перезагрузка и закрытие конкретных вкладок по id, заголовку или домену.
   - Chrome DevTools Protocol (`http://127.0.0.1:9222/json/...`), если браузер запущен с отладочным портом.
   - Нативный резерв ОС (`xdg-open` / `google-chrome` / `firefox` для открытия новых вкладок и MPRIS для
     обнаружения играющих вкладок без настроек).
2. Приложения ПК (`pc_apps`):
   - Поиск установленных `.desktop`-приложений (системные, Snap, Flatpak, локальные) с русскими синонимами.
   - Список запущенных приложений пользователя с суммарным потреблением памяти (МБ) и числом процессов.
   - Запуск приложений в отдельной сессии и безопасное завершение (`SIGTERM`) с защитой системных служб и Jarvis.
3. Службы `systemd` (`pc_services`):
   - Просмотр пользовательских (`--user`) и системных (`system`, только чтение) служб, чтение логов `journalctl`.
   - Запуск, остановка, перезапуск, включение и выключение автозапуска пользовательских служб.
   - Создание новых пользовательских служб (`~/.config/systemd/user/<name>.service`) и удаление созданных.
4. Поиск в терминале (`pc_terminal_search`):
   - Безопасный поиск без shell-инъекций (`execve` напрямую, без `shell=True`): по процессам (`processes`),
     занятым сетевым портам (`ports`), тексту в коде и документах (`text`, исключая `.env*` и ключи), именам
     файлов (`files`) и системному журналу (`logs`).
"""
from __future__ import annotations

import asyncio
import configparser
import contextlib
import html
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import websockets

from . import files, pc

TIMEOUT = 6.0
MAX_OUT_CHARS = 8000

# Процессы, которые нельзя закрывать через pc_apps (ядро, оболочка рабочего стола, звуковой сервер, SSH)
PROTECTED_PROCS = frozenset({
    "systemd", "init", "dbus-daemon", "dbus-broker", "gnome-shell", "gnome-session-binary",
    "mutter", "kwin_wayland", "kwin_x11", "plasmashell", "sway", "hyprland", "xwayland", "xorg",
    "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio", "sshd", "tailscaled",
    "jarvis", "jarvis-app", "uvicorn",
})

# Пользовательские службы, которые нельзя останавливать или удалять вслепую (ломают рабочий стол или само ядро)
PROTECTED_SERVICES = frozenset({
    "jarvis-core", "dbus", "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio",
    "gnome-session", "xdg-desktop-portal", "xdg-document-portal",
})

# Русские разговорные названия частых программ → ключевые слова для поиска .desktop или бинарника
APP_ALIASES: dict[str, tuple[str, ...]] = {
    "хром": ("google-chrome", "chromium", "chrome"),
    "гугл хром": ("google-chrome", "chrome"),
    "браузер": ("google-chrome", "firefox", "chromium", "brave"),
    "файрфокс": ("firefox",),
    "лиса": ("firefox",),
    "телеграм": ("telegram", "org.telegram.desktop"),
    "телега": ("telegram", "org.telegram.desktop"),
    "код": ("code", "visual studio code", "codium"),
    "вскод": ("code", "visual studio code"),
    "vscode": ("code", "visual studio code"),
    "терминал": ("gnome-terminal", "ptyxis", "konsole", "alacritty", "kitty", "tilix", "xterm"),
    "файлы": ("nautilus", "org.gnome.nautilus", "dolphin", "thunar", "nemo"),
    "проводник": ("nautilus", "org.gnome.nautilus"),
    "обсидиан": ("obsidian",),
    "дискорд": ("discord",),
    "спотифай": ("spotify",),
    "стим": ("steam",),
    "влц": ("vlc",),
    "калькулятор": ("gnome-calculator", "kcalc", "calculator"),
    "настройки": ("gnome-control-center", "systemsettings"),
}

DESKTOP_DIRS = (
    Path("/usr/share/applications"),
    Path("/usr/local/share/applications"),
    Path("/var/lib/snapd/desktop/applications"),
    Path("/var/lib/flatpak/exports/share/applications"),
    Path.home() / ".local/share/applications",
    Path.home() / ".local/share/flatpak/exports/share/applications",
)

SKIP_SEARCH_DIRS = (
    ".git", "node_modules", ".venv", "venv", "target", "__pycache__", ".pytest_cache",
    ".cache", ".local/share/Trash", ".mozilla", ".config/google-chrome", ".ssh", ".gnupg",
)

SERVICE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.@-]{0,62}$")
NEW_SERVICE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,48}$")

# ── Описания инструментов для VoiceRouter и Brain ────────────────────────────

TABS_TOOL = {
    "name": "pc_browser_tabs",
    "description": "Управление вкладками браузера на компьютере. action: list — показать открытые вкладки; "
                   "open — открыть новую вкладку с адресом url; close — закрыть вкладку по tab_id или по совпадению "
                   "query с названием/адресом сайта (например, «youtube», «маркет»); activate — переключиться на "
                   "вкладку по tab_id или query; reload — обновить вкладку; read — прочитать текст открытой вкладки "
                   "(активной или по tab_id / query / url) для пересказа или перевода; sessions — показать сохранённые "
                   "рабочие сессии вкладок; save_session — сохранить текущие вкладки под именем session (close_saved=true "
                   "сразу закроет их); restore_session — открыть все вкладки из сессии session; delete_session — удалить сессию.",
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "list", "open", "close", "activate", "reload", "read",
                    "sessions", "save_session", "restore_session", "delete_session",
                ],
            },
            "url": {"type": "string"},
            "tab_id": {"type": "string"},
            "query": {"type": "string"},
            "session": {"type": "string"},
            "close_saved": {"type": "boolean"},
        },
        "required": ["action"],
    },
}

APPS_TOOL = {
    "name": "pc_apps",
    "description": "Приложения на компьютере: посмотреть запущенные или установленные, запустить или закрыть программу. "
                   "action: running — список запущенных программ и сколько памяти занимают; installed — найти "
                   "установленные программы (необязательный фильтр query); launch — запустить приложение по названию "
                   "query («телеграм», «хром», «код», «терминал», «обсидиан»); close — закрыть запущенное приложение "
                   "по названию query.",
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["running", "installed", "launch", "close"]},
            "query": {"type": "string"},
        },
        "required": ["action"],
    },
}

SERVICES_TOOL = {
    "name": "pc_services",
    "description": "Службы systemd на компьютере: проверить состояние, логи, запустить, перезапустить, остановить "
                   "или добавить новую пользовательскую службу. action: list — список служб (фильтр query, "
                   "scope: user или system); logs — последние строки журнала службы unit; start / stop / restart / "
                   "enable / disable — управление пользовательской службой unit; create — создать новую службу "
                   "в ~/.config/systemd/user/ (нужны unit, exec_start, необязательно workdir и description); "
                   "remove — удалить созданную пользовательскую службу unit.",
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "logs", "start", "stop", "restart", "enable", "disable", "create", "remove"],
            },
            "unit": {"type": "string"},
            "query": {"type": "string"},
            "scope": {"type": "string", "enum": ["user", "system"]},
            "exec_start": {"type": "string"},
            "workdir": {"type": "string"},
            "description": {"type": "string"},
        },
        "required": ["action"],
    },
}

TERMINAL_SEARCH_TOOL = {
    "name": "pc_terminal_search",
    "description": "Поиск и диагностика в терминале на компьютере (только чтение, безопасно). "
                   "kind: processes — поиск запущенных процессов по имени/команде query (пусто — топ по памяти); "
                   "ports — какие программы слушают сетевые порты (фильтр query, например «8000»); "
                   "text — быстрый поиск строки query внутри файлов кода и заметок (как ripgrep/grep); "
                   "files — поиск файлов и папок по части имени query; "
                   "logs — поиск по системному журналу journalctl по строке query.",
    "input_schema": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["processes", "ports", "text", "files", "logs"]},
            "query": {"type": "string"},
            "path": {"type": "string"},
        },
        "required": ["kind"],
    },
}

TOOLS = [TABS_TOOL, APPS_TOOL, SERVICES_TOOL, TERMINAL_SEARCH_TOOL]
READ_ACTIONS = {
    "pc_browser_tabs": frozenset({"list", "read", "sessions"}),
    "pc_apps": frozenset({"running", "installed"}),
    "pc_services": frozenset({"list", "logs"}),
    "pc_terminal_search": frozenset({"processes", "ports", "text", "files", "logs"}),
}


class WorkstationError(Exception):
    pass


def is_read_only(tool_name: str, args: dict) -> bool:
    if tool_name == "pc_terminal_search":
        return True
    allowed = READ_ACTIONS.get(tool_name)
    return bool(allowed and str(args.get("action") or "") in allowed)


async def _exec(*args: str, timeout: float = TIMEOUT, check: bool = True) -> tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as e:
        raise WorkstationError(f"не найдена программа {args[0]}") from e
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError as e:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise WorkstationError(f"{args[0]} не ответил за {timeout:g} с") from e
    out = out_b.decode("utf-8", errors="replace")
    err = err_b.decode("utf-8", errors="replace")
    if check and proc.returncode != 0:
        detail = (err.strip() or out.strip() or f"код {proc.returncode}")[:240]
        raise WorkstationError(f"{args[0]}: {detail}")
    return proc.returncode or 0, out, err


def _clean_unit(raw: str) -> str:
    u = raw.strip()
    if u.endswith(".service"):
        u = u[:-8]
    if not SERVICE_NAME_RE.match(u):
        raise WorkstationError(f"недопустимое имя службы: {raw!r}")
    return u


def _strip_exec_codes(cmd: str) -> list[str]:
    """Разбирает строку Exec из .desktop, убирая подстановки %U, %u, %F, %f и кавычки."""
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return []
    out = [p for p in parts if not p.startswith("%")]
    if out and out[0] == "env":
        idx = 1
        while idx < len(out) and "=" in out[idx] and not out[idx].startswith("-"):
            idx += 1
        out = out[idx:]
    return out


class BrowserBridge:
    """Живой WebSocket-мост к расширению браузера (`extensions/jarvis-tabs`)."""

    def __init__(self):
        self.ws: Any = None
        self.tabs: list[dict] = []
        self.updated_at: float = 0.0
        self._seq = 0
        self._pending: dict[int, asyncio.Future] = {}

    @property
    def connected(self) -> bool:
        return self.ws is not None

    def attach(self, ws: Any) -> None:
        self.ws = ws
        self.updated_at = time.time()

    def detach(self, ws: Any) -> None:
        if self.ws is ws:
            self.ws = None
            self.tabs = []
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(WorkstationError("расширение браузера отключилось"))
            self._pending.clear()

    def on_message(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "tabs" and isinstance(msg.get("tabs"), list):
            self.tabs = [
                {
                    "id": str(t.get("id", "")),
                    "window_id": t.get("windowId"),
                    "title": str(t.get("title") or "")[:200],
                    "url": str(t.get("url") or "")[:500],
                    "active": bool(t.get("active")),
                    "audible": bool(t.get("audible")),
                    "pinned": bool(t.get("pinned")),
                }
                for t in msg["tabs"]
                if isinstance(t, dict)
            ]
            self.updated_at = time.time()
        elif kind == "result" and isinstance(msg.get("id"), int):
            fut = self._pending.pop(msg["id"], None)
            if fut and not fut.done():
                if msg.get("error"):
                    fut.set_exception(WorkstationError(str(msg["error"])))
                else:
                    fut.set_result(msg.get("data"))

    async def command(self, action: str, **params) -> Any:
        if self.ws is None:
            raise WorkstationError("расширение браузера не подключено")
        self._seq += 1
        req_id = self._seq
        fut = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            await self.ws.send_text(json.dumps({"type": "cmd", "id": req_id, "action": action, **params}))
            return await asyncio.wait_for(fut, timeout=5.0)
        except TimeoutError as e:
            self._pending.pop(req_id, None)
            raise WorkstationError("браузер не ответил на команду вовремя") from e


class Workstation:
    def __init__(
        self,
        search_roots: tuple[Path, ...] = (),
        cdp_url: str = "",
        opener=files.open_path,
        runner=_exec,
        confirm=None,
        sessions_file: Path | None = None,
    ):
        self.search_roots = search_roots
        self.cdp_url = (cdp_url or os.getenv("JARVIS_CDP_URL", "http://127.0.0.1:9222")).rstrip("/")
        self._open = opener
        self._exec = runner
        self.confirm = confirm  # Confirmations для опасных действий от имени модели
        self.sessions_file = sessions_file or (Path.home() / ".local" / "share" / "jarvis" / "tab_sessions.json")
        self.bridge = BrowserBridge()
        self._desktop_cache: tuple[float, list[dict]] | None = None
        self._cdp_ws: Any = None
        self._cdp_seq = 0
        self._cdp_lock = asyncio.Lock()

    # ── 1. Вкладки браузера ──────────────────────────────────────────────────

    async def _cdp_ws_call(self, method: str, params: dict | None = None, session_id: str = "") -> dict | None:
        """Официальный мост Chrome 146+ через ~/.config/google-chrome/DevToolsActivePort (chrome://inspect/#remote-debugging)."""
        port_file = Path.home() / ".config" / "google-chrome" / "DevToolsActivePort"
        if not port_file.is_file():
            return None
        async with self._cdp_lock:
            if self._cdp_ws is None:
                try:
                    lines = port_file.read_text(encoding="utf-8").strip().splitlines()
                    if len(lines) < 2 or not lines[0].isdigit():
                        return None
                    uri = f"ws://127.0.0.1:{lines[0]}{lines[1]}"
                    self._cdp_ws = await websockets.connect(uri, open_timeout=8.0, close_timeout=1.0)
                except Exception:
                    self._cdp_ws = None
                    return None
            self._cdp_seq += 1
            req_id = self._cdp_seq
            frame: dict[str, Any] = {"id": req_id, "method": method, "params": params or {}}
            if session_id:
                frame["sessionId"] = session_id
            try:
                await self._cdp_ws.send(json.dumps(frame))
                while True:
                    raw = await asyncio.wait_for(self._cdp_ws.recv(), timeout=5.0)
                    msg = json.loads(raw)
                    if msg.get("id") == req_id:
                        return msg.get("result") or {}
            except Exception:
                with contextlib.suppress(Exception):
                    await self._cdp_ws.close()
                self._cdp_ws = None
                return None

    async def _cdp_tabs(self) -> list[dict] | None:
        ws_res = await self._cdp_ws_call("Target.getTargets")
        if ws_res and isinstance(ws_res.get("targetInfos"), list):
            return [
                {
                    "id": str(t.get("targetId", "")),
                    "title": str(t.get("title") or "")[:200],
                    "url": str(t.get("url") or "")[:500],
                    "active": bool(t.get("attached")),
                    "audible": False,
                }
                for t in ws_res["targetInfos"]
                if isinstance(t, dict) and t.get("type") == "page" and not str(t.get("url") or "").startswith("chrome://omnibox")
            ]
        if not self.cdp_url:
            return None
        try:
            async with httpx.AsyncClient(timeout=1.2) as client:
                r = await client.get(f"{self.cdp_url}/json/list")
                if r.status_code != 200:
                    return None
                raw = r.json()
        except Exception:
            return None
        return [
            {
                "id": str(t.get("id", "")),
                "title": str(t.get("title") or "")[:200],
                "url": str(t.get("url") or "")[:500],
                "active": False,
                "audible": False,
            }
            for t in raw
            if isinstance(t, dict) and t.get("type") == "page"
        ]

    async def list_tabs(self) -> dict:
        if self.bridge.connected:
            with contextlib.suppress(WorkstationError):
                await self.bridge.command("sync")
            return {"mode": "extension", "tabs": self.bridge.tabs}
        cdp = await self._cdp_tabs()
        if cdp is not None:
            return {"mode": "cdp", "tabs": cdp}
        # Фолбэк без расширения: показываем медиа-вкладки из MPRIS
        mpris_tabs: list[dict] = []
        with contextlib.suppress(Exception):
            for p in await pc.PC().players():
                if any(b in p["app"].lower() for b in ("chrom", "firefox", "brave", "vivaldi", "opera", "edge")):
                    mpris_tabs.append({
                        "id": f"mpris:{p['bus']}",
                        "title": p["track"] or p["app"],
                        "url": "",
                        "active": p["status"] == "Playing",
                        "audible": p["status"] == "Playing",
                    })
        return {"mode": "basic", "tabs": mpris_tabs}

    async def open_tab(self, url: str) -> dict:
        clean = pc.clean_url(url)
        if self.bridge.connected:
            tab = await self.bridge.command("open", url=clean)
            return {"ok": True, "url": clean, "mode": "extension", "tab": tab}
        if await self._cdp_tabs() is not None:
            with contextlib.suppress(Exception):
                async with httpx.AsyncClient(timeout=2.0) as client:
                    r = await client.put(f"{self.cdp_url}/json/new?{clean}")
                    if r.status_code == 200:
                        return {"ok": True, "url": clean, "mode": "cdp"}
        self._open(clean)
        return {"ok": True, "url": clean, "mode": "os"}

    @staticmethod
    def _match_tabs(tabs: list[dict], tab_id: str = "", query: str = "") -> list[dict]:
        tid = tab_id.strip()
        if tid:
            return [t for t in tabs if str(t["id"]) == tid]
        q = query.strip().lower()
        if not q:
            return []
        return [t for t in tabs if q in t.get("title", "").lower() or q in t.get("url", "").lower()]

    async def close_tabs(self, tab_id: str = "", query: str = "") -> dict:
        if not tab_id.strip() and not query.strip():
            raise WorkstationError("укажите tab_id или query (название или сайт вкладки для закрытия)")
        info = await self.list_tabs()
        matched = self._match_tabs(info["tabs"], tab_id, query)
        if info["mode"] == "extension":
            if not matched:
                raise WorkstationError(f"вкладка не найдена: {query or tab_id}")
            ids = [int(t["id"]) if str(t["id"]).isdigit() else t["id"] for t in matched]
            await self.bridge.command("close", tab_ids=ids)
            return {"ok": True, "closed": [t["title"] or t["url"] for t in matched]}
        if info["mode"] == "cdp":
            if not matched:
                raise WorkstationError(f"вкладка не найдена: {query or tab_id}")
            if self._cdp_ws is not None:
                for t in matched:
                    await self._cdp_ws_call("Target.closeTarget", {"targetId": t["id"]})
            else:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    for t in matched:
                        await client.get(f"{self.cdp_url}/json/close/{t['id']}")
            return {"ok": True, "closed": [t["title"] or t["url"] for t in matched]}
        raise WorkstationError(
            "для закрытия отдельных вкладок в Chrome/Firefox подключите расширение из папки "
            "extensions/jarvis-tabs (в chrome://extensions → «Загрузить распакованное расширение»). "
            "Закрыть весь браузер целиком можно через закрытие приложения «хром»."
        )

    async def activate_tab(self, tab_id: str = "", query: str = "", reload: bool = False) -> dict:
        info = await self.list_tabs()
        matched = self._match_tabs(info["tabs"], tab_id, query)
        if info["mode"] == "extension":
            if not matched and reload and not tab_id and not query:
                active = [t for t in info["tabs"] if t.get("active")]
                matched = active[:1]
            if not matched:
                raise WorkstationError(f"вкладка не найдена: {query or tab_id}")
            target = matched[0]
            tid = int(target["id"]) if str(target["id"]).isdigit() else target["id"]
            await self.bridge.command("reload" if reload else "activate", tab_id=tid, window_id=target.get("window_id"))
            return {"ok": True, "tab": target["title"] or target["url"]}
        if info["mode"] == "cdp" and not reload:
            if not matched:
                raise WorkstationError(f"вкладка не найдена: {query or tab_id}")
            target = matched[0]
            if self._cdp_ws is not None:
                await self._cdp_ws_call("Target.activateTarget", {"targetId": target["id"]})
            else:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    await client.get(f"{self.cdp_url}/json/activate/{target['id']}")
            return {"ok": True, "tab": target["title"] or target["url"]}
        raise WorkstationError("переключение между вкладками требует подключённого расширения extensions/jarvis-tabs")

    @staticmethod
    def _html_to_text(raw_html: str) -> tuple[str, str]:
        title_m = re.search(r"<title[^>]*>(.*?)</title>", raw_html, flags=re.I | re.S)
        title = html.unescape(re.sub(r"\s+", " ", title_m.group(1)).strip()) if title_m else ""
        cleaned = re.sub(r"<(script|style|noscript|svg|title)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
        cleaned = re.sub(r"</?(p|div|br|li|h[1-6]|tr|article|section)[^>]*>", "\n", cleaned, flags=re.I)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        text = html.unescape(cleaned)
        lines = [" ".join(line.split()) for line in text.splitlines()]
        body = "\n".join(line for line in lines if line)
        return title[:200], body[:12000]

    async def read_tab(self, tab_id: str = "", query: str = "", url: str = "") -> dict:
        """Прочитать содержимое открытой вкладки (через расширение, CDP или загрузку публичного URL)."""
        info = await self.list_tabs()
        matched = self._match_tabs(info["tabs"], tab_id, query) if (tab_id.strip() or query.strip()) else []
        target = matched[0] if matched else next((t for t in info["tabs"] if t.get("active")), (info["tabs"][0] if info["tabs"] else None))

        if info["mode"] == "extension":
            tid = int(target["id"]) if target and str(target.get("id", "")).isdigit() else 0
            data = await self.bridge.command("read", tab_id=tid)
            if isinstance(data, dict) and (data.get("text") or data.get("title")):
                return {
                    "ok": True,
                    "mode": "extension",
                    "id": str(data.get("id", tid or "")),
                    "title": str(data.get("title") or ""),
                    "url": str(data.get("url") or ""),
                    "selection": str(data.get("selection") or ""),
                    "text": str(data.get("text") or "")[:12000],
                }

        if info["mode"] == "cdp" and target and self._cdp_ws is not None:
            attached = await self._cdp_ws_call("Target.attachToTarget", {"targetId": target["id"], "flatten": True})
            sid = str((attached or {}).get("sessionId") or "")
            if sid:
                try:
                    ev = await self._cdp_ws_call(
                        "Runtime.evaluate",
                        {
                            "expression": "JSON.stringify({title: document.title, url: location.href, text: (document.body && document.body.innerText || '').slice(0, 12000)})",
                            "returnByValue": True,
                        },
                        session_id=sid,
                    )
                    val = ((ev or {}).get("result") or {}).get("value")
                    if isinstance(val, str):
                        parsed = json.loads(val)
                        return {
                            "ok": True,
                            "mode": "cdp",
                            "id": str(target["id"]),
                            "title": str(parsed.get("title") or target.get("title") or ""),
                            "url": str(parsed.get("url") or target.get("url") or ""),
                            "selection": "",
                            "text": str(parsed.get("text") or "")[:12000],
                        }
                finally:
                    with contextlib.suppress(Exception):
                        await self._cdp_ws_call("Target.detachFromTarget", {"sessionId": sid})

        fallback_url = (url or (target or {}).get("url") or "").strip()
        if not fallback_url and query.strip().startswith(("http://", "https://")):
            fallback_url = query.strip()
        if fallback_url.startswith(("http://", "https://")):
            try:
                async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                    resp = await client.get(fallback_url, headers={"User-Agent": "Mozilla/5.0 Jarvis/1.0"})
                    resp.raise_for_status()
                title, body = self._html_to_text(resp.text)
                return {
                    "ok": True,
                    "mode": "fetch",
                    "id": str((target or {}).get("id") or ""),
                    "title": title or str((target or {}).get("title") or fallback_url),
                    "url": str(resp.url),
                    "selection": "",
                    "text": body,
                }
            except httpx.HTTPError as e:
                raise WorkstationError(f"не удалось прочитать страницу {fallback_url}: {e}") from e

        raise WorkstationError(
            "не удалось прочитать активную вкладку: подключите расширение extensions/jarvis-tabs в браузере "
            "или укажите URL страницы."
        )

    def _load_sessions_raw(self) -> dict[str, dict]:
        if not self.sessions_file.is_file():
            return {}
        try:
            data = json.loads(self.sessions_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_sessions_raw(self, data: dict[str, dict]) -> None:
        self.sessions_file.parent.mkdir(parents=True, exist_ok=True)
        self.sessions_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def list_tab_sessions(self) -> list[dict]:
        raw = self._load_sessions_raw()
        out = [
            {
                "name": name,
                "saved_at": float(item.get("saved_at") or 0),
                "tabs": [
                    {"title": str(t.get("title") or ""), "url": str(t.get("url") or "")}
                    for t in (item.get("tabs") or [])
                    if isinstance(t, dict) and str(t.get("url") or "").startswith(("http://", "https://"))
                ],
            }
            for name, item in raw.items()
            if isinstance(item, dict)
        ]
        out.sort(key=lambda s: -s["saved_at"])
        return out

    async def save_tab_session(self, name: str, query: str = "", close_saved: bool = False) -> dict:
        clean_name = " ".join((name or "").split())[:60]
        if not clean_name:
            raise WorkstationError("укажите название сессии вкладок (например, «работа» или «исследование»)")
        info = await self.list_tabs()
        source = self._match_tabs(info["tabs"], "", query) if query.strip() else info["tabs"]
        valid = [
            t for t in source
            if str(t.get("url") or "").startswith(("http://", "https://"))
        ]
        if not valid:
            raise WorkstationError("нет открытых http/https вкладок для сохранения в сессию")
        raw = self._load_sessions_raw()
        raw[clean_name] = {
            "saved_at": round(time.time(), 1),
            "tabs": [{"title": t.get("title") or "", "url": t["url"]} for t in valid[:50]],
        }
        self._save_sessions_raw(raw)
        closed = 0
        if close_saved and info["mode"] in ("extension", "cdp"):
            for t in valid:
                with contextlib.suppress(WorkstationError):
                    await self.close_tabs(tab_id=str(t["id"]))
                    closed += 1
        return {"ok": True, "name": clean_name, "count": len(valid), "closed": closed}

    async def restore_tab_session(self, name: str) -> dict:
        clean_name = " ".join((name or "").split())
        raw = self._load_sessions_raw()
        found = raw.get(clean_name)
        if found is None:
            low = clean_name.lower()
            for k, v in raw.items():
                if k.lower() == low:
                    clean_name, found = k, v
                    break
        if not isinstance(found, dict) or not found.get("tabs"):
            raise WorkstationError(f"сессия вкладок «{clean_name}» не найдена")
        opened = 0
        for t in found["tabs"][:25]:
            url = str(t.get("url") or "")
            if url.startswith(("http://", "https://")):
                await self.open_tab(url)
                opened += 1
        return {"ok": True, "name": clean_name, "opened": opened}

    def delete_tab_session(self, name: str) -> dict:
        clean_name = " ".join((name or "").split())
        raw = self._load_sessions_raw()
        key = next((k for k in raw if k.lower() == clean_name.lower()), "")
        if not key:
            raise WorkstationError(f"сессия вкладок «{clean_name}» не найдена")
        raw.pop(key, None)
        self._save_sessions_raw(raw)
        return {"ok": True, "name": key}

    # ── Глобальная горячая клавиша Быстрого окна (GNOME Wayland/X11) ─────────

    async def quick_hotkey_status(self) -> dict:
        """Проверяет текущую системную комбинацию клавиш для `jarvis-app --quick` в GNOME."""
        if not shutil.which("gsettings"):
            return {"supported": False, "configured": False, "binding": ""}
        base = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/jarvis-quick/"
        rc, out, _ = await self._exec("gsettings", "get", "org.gnome.settings-daemon.plugins.media-keys", "custom-keybindings", check=False)
        if rc != 0 or "jarvis-quick" not in out:
            return {"supported": True, "configured": False, "binding": ""}
        rc_b, bind_raw, _ = await self._exec("gsettings", "get", base, "binding", check=False)
        binding = bind_raw.strip().strip("'\"") if rc_b == 0 else ""
        return {"supported": True, "configured": bool(binding), "binding": binding}

    async def setup_quick_hotkey(self, binding: str = "<Super>j", command: str = "") -> dict:
        """Регистрирует глобальный хоткей GNOME для вызова `jarvis-app --quick`."""
        clean_bind = binding.strip() or "<Super>j"
        if not re.fullmatch(r"(?:<[A-Za-z0-9]+>)+[A-Za-z0-9_]+", clean_bind):
            raise WorkstationError(f"недопустимая комбинация клавиш: {clean_bind}")
        if not shutil.which("gsettings"):
            raise WorkstationError("настройка системного хоткея поддерживается в GNOME (не найден gsettings)")
        cmd = command.strip() or f"{Path.home() / '.local' / 'bin' / 'jarvis-app'} --quick"
        slot = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/jarvis-quick/"
        schema = "org.gnome.settings-daemon.plugins.media-keys"
        entry_schema = f"{schema}.custom-keybinding:{slot}"

        _, raw_list, _ = await self._exec("gsettings", "get", schema, "custom-keybindings", check=False)
        existing = re.findall(r"'([^']+)'", raw_list)
        if slot not in existing:
            existing.append(slot)
        formatted_list = "[" + ", ".join(f"'{p}'" for p in existing) + "]"

        await self._exec("gsettings", "set", schema, "custom-keybindings", formatted_list)
        await self._exec("gsettings", "set", entry_schema, "name", "Jarvis — Быстрое окно")
        await self._exec("gsettings", "set", entry_schema, "command", cmd)
        await self._exec("gsettings", "set", entry_schema, "binding", clean_bind)
        return {"ok": True, "binding": clean_bind, "command": cmd}

    # ── 2. Приложения ПК (.desktop и процессы пользователя) ──────────────────

    def installed_apps(self, query: str = "") -> list[dict]:
        now = time.monotonic()
        if self._desktop_cache and now - self._desktop_cache[0] < 60.0:
            apps = self._desktop_cache[1]
        else:
            apps = self._scan_desktop_entries()
            self._desktop_cache = (now, apps)
        q = query.strip().lower()
        if not q:
            return apps[:80]
        expanded = {q, *APP_ALIASES.get(q, ())}
        scored: list[tuple[int, dict]] = []
        for app in apps:
            hay_name = f"{app['name']} {app['name_en']}".lower()
            hay_all = f"{hay_name} {app['id']} {app['exec_bin']} {app['keywords']}".lower()
            if any(term == app["name"].lower() or term == app["exec_bin"].lower() or term == app["id"].lower() for term in expanded):
                scored.append((0, app))
            elif any(hay_name.startswith(term) for term in expanded):
                scored.append((1, app))
            elif any(term in hay_all for term in expanded):
                scored.append((2, app))
        scored.sort(key=lambda x: (x[0], x[1]["name"].lower()))
        return [x[1] for x in scored[:40]]

    @staticmethod
    def _scan_desktop_entries() -> list[dict]:
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        out: list[dict] = []
        for folder in reversed(DESKTOP_DIRS):  # пользовательские перекрывают системные
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("*.desktop")):
                desktop_id = path.stem
                if desktop_id in seen_ids:
                    continue
                cp = configparser.ConfigParser(interpolation=None)
                try:
                    cp.read(path, encoding="utf-8")
                except Exception:
                    continue
                if "Desktop Entry" not in cp:
                    continue
                sec = cp["Desktop Entry"]
                if sec.get("Type", "Application") != "Application":
                    continue
                if sec.get("NoDisplay", "").lower() == "true" or sec.get("Hidden", "").lower() == "true":
                    continue
                raw_exec = sec.get("Exec", "").strip()
                argv = _strip_exec_codes(raw_exec)
                if not argv:
                    continue
                name_ru = sec.get("Name[ru]") or sec.get("Name") or desktop_id
                name_en = sec.get("Name") or name_ru
                norm_key = name_ru.strip().lower()
                seen_ids.add(desktop_id)
                if norm_key in seen_names:
                    continue
                seen_names.add(norm_key)
                out.append({
                    "id": desktop_id,
                    "name": name_ru.strip(),
                    "name_en": name_en.strip(),
                    "comment": (sec.get("Comment[ru]") or sec.get("Comment") or "").strip()[:140],
                    "exec_bin": Path(argv[0]).name,
                    "argv": argv,
                    "keywords": (sec.get("Keywords[ru]") or sec.get("Keywords") or "").strip(),
                })
        out.sort(key=lambda a: a["name"].lower())
        return out

    def running_apps(self) -> list[dict]:
        """Сгруппированный список запущенных программ текущего пользователя."""
        uid = os.getuid() if hasattr(os, "getuid") else -1
        installed = {a["exec_bin"].lower(): a["name"] for a in self.installed_apps()}
        groups: dict[str, dict] = {}
        proc_root = Path("/proc")
        if not proc_root.is_dir():
            return []

        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                if uid >= 0 and entry.stat().st_uid != uid:
                    continue
                raw_cmd = (entry / "cmdline").read_bytes()
                if not raw_cmd:
                    continue  # потоки ядра
                args = [p.decode("utf-8", errors="replace") for p in raw_cmd.split(b"\x00") if p]
                if not args:
                    continue
                comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue

            # Дочерние процессы браузеров/Electron (--type=renderer, crashpad, zygote) складываем в родительскую группу
            joined = " ".join(args[:4])
            is_helper = "--type=" in joined or "crashpad" in comm
            exe_name = Path(args[0]).name
            if exe_name in ("python", "python3", "node", "bash", "sh") and len(args) > 1:
                key = f"{exe_name}:{Path(args[1]).name}"
            elif "chrome" in exe_name or comm == "chrome":
                key = "chrome"
            elif "code" == exe_name or "/usr/share/code/" in args[0]:
                key = "code"
            else:
                key = comm.lower() or exe_name.lower()

            if key in ("systemd", "(sd-pam)", "dbus-daemon", "dbus-broker", " bash", "ps"):
                continue

            rss_kb = 0
            with contextlib.suppress(OSError):
                for line in (entry / "status").read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith("VmRSS:"):
                        nums = line.split()
                        if len(nums) >= 2 and nums[1].isdigit():
                            rss_kb = int(nums[1])
                        break

            grp = groups.get(key)
            if grp is None:
                title = (
                    "Google Chrome" if key == "chrome"
                    else "Visual Studio Code" if key == "code"
                    else installed.get(key) or installed.get(exe_name.lower()) or key
                )
                grp = {
                    "key": key,
                    "name": title,
                    "pid": pid,
                    "pids": [],
                    "procs": 0,
                    "mem_mb": 0.0,
                    "protected": key in PROTECTED_PROCS or exe_name.lower() in PROTECTED_PROCS or "jarvis" in key,
                }
                groups[key] = grp
            if not is_helper and pid < grp["pid"]:
                grp["pid"] = pid
            if not is_helper:
                grp["pids"].append(pid)
            grp["procs"] += 1
            grp["mem_mb"] = round(grp["mem_mb"] + rss_kb / 1024.0, 1)

        res = [g for g in groups.values() if g["mem_mb"] >= 5.0 or not g["protected"]]
        res.sort(key=lambda g: (-g["mem_mb"], g["name"].lower()))
        for g in res:
            g["mem_mb"] = round(g["mem_mb"])
        return res[:50]

    def launch_app(self, query: str) -> dict:
        q = query.strip()
        if not q:
            raise WorkstationError("укажите название приложения для запуска")
        matches = self.installed_apps(q)
        if matches:
            chosen = matches[0]
            if shutil.which("gtk-launch"):
                subprocess.Popen(
                    ["gtk-launch", chosen["id"]],
                    start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            else:
                subprocess.Popen(
                    chosen["argv"],
                    start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            return {"ok": True, "name": chosen["name"], "id": chosen["id"]}

        # Фолбэк: бинарник из APP_ALIASES или точное имя программы в PATH (без аргументов)
        candidates = APP_ALIASES.get(q.lower(), (q.lower(),))
        for cand in candidates:
            if re.fullmatch(r"[a-zA-Z0-9._+-]{2,40}", cand) and shutil.which(cand):
                subprocess.Popen(
                    [cand],
                    start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                return {"ok": True, "name": cand, "id": cand}
        raise WorkstationError(f"приложение «{q}» не найдено среди установленных")

    def close_app(self, query: str) -> dict:
        q = query.strip().lower()
        if not q:
            raise WorkstationError("укажите название запущенного приложения для закрытия")
        expanded = {q, *APP_ALIASES.get(q, ())}
        running = self.running_apps()
        matched = [
            g for g in running
            if any(term in g["key"].lower() or term in g["name"].lower() for term in expanded)
        ]
        if not matched:
            raise WorkstationError(f"приложение «{query.strip()}» сейчас не запущено")
        target = matched[0]
        if target["protected"]:
            raise WorkstationError(f"нельзя остановить системный процесс или сам Jarvis («{target['name']}»)")
        pids = target["pids"] or [target["pid"]]
        killed = 0
        for pid in pids:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGTERM)
                killed += 1
        return {"ok": True, "name": target["name"], "key": target["key"], "signaled": killed}

    # ── 3. Службы systemd (просмотр, логи, старт/стоп/рестарт, создание) ─────

    async def list_services(self, scope: str = "user", query: str = "") -> list[dict]:
        sc = "system" if scope == "system" else "user"
        base = ("systemctl", "--user") if sc == "user" else ("systemctl",)
        _, out, _ = await self._exec(*base, "list-units", "--type=service", "--all", "--output=json", check=False)
        try:
            units = json.loads(out) if out.strip().startswith("[") else []
        except ValueError:
            units = []

        enabled_map: dict[str, str] = {}
        _, uf_out, _ = await self._exec(*base, "list-unit-files", "--type=service", "--output=json", check=False)
        with contextlib.suppress(ValueError):
            for row in json.loads(uf_out) if uf_out.strip().startswith("[") else []:
                if isinstance(row, dict) and row.get("unit_file"):
                    enabled_map[str(row["unit_file"]).removesuffix(".service")] = str(row.get("state") or "")

        user_dir = Path.home() / ".config" / "systemd" / "user"
        q = query.strip().lower()
        result: list[dict] = []
        seen: set[str] = set()

        for u in units:
            if not isinstance(u, dict):
                continue
            raw_id = str(u.get("unit") or "")
            if not raw_id.endswith(".service") or u.get("load") == "not-found":
                continue
            short = raw_id[:-8]
            seen.add(short)
            desc = str(u.get("description") or short)
            if q and q not in short.lower() and q not in desc.lower():
                continue
            custom = sc == "user" and (user_dir / raw_id).is_file() and not short.startswith("jarvis-")
            result.append({
                "unit": short,
                "scope": sc,
                "description": desc,
                "active": str(u.get("active") or ""),
                "sub": str(u.get("sub") or ""),
                "enabled": enabled_map.get(short, "") in ("enabled", "enabled-runtime"),
                "unit_file_state": enabled_map.get(short, ""),
                "protected": short in PROTECTED_SERVICES or sc == "system",
                "custom": custom,
            })

        # Также включаем созданные, но ещё ни разу не запускавшиеся unit-файлы из ~/.config/systemd/user/
        if sc == "user" and user_dir.is_dir():
            for p in sorted(user_dir.glob("*.service")):
                short = p.stem
                if short in seen or "@" in short:
                    continue
                if q and q not in short.lower():
                    continue
                result.append({
                    "unit": short,
                    "scope": "user",
                    "description": short,
                    "active": "inactive",
                    "sub": "dead",
                    "enabled": enabled_map.get(short, "") == "enabled",
                    "unit_file_state": enabled_map.get(short, "disabled"),
                    "protected": short in PROTECTED_SERVICES,
                    "custom": not short.startswith("jarvis-"),
                })

        result.sort(key=lambda s: (
            0 if s["unit"].startswith("jarvis-") else (1 if s["custom"] else 2),
            0 if s["active"] == "active" else 1,
            s["unit"].lower(),
        ))
        return result[:80]

    async def service_logs(self, unit: str, scope: str = "user", lines: int = 40) -> str:
        u = _clean_unit(unit)
        n = max(5, min(int(lines or 40), 200))
        args = ("journalctl", *(("--user",) if scope != "system" else ()), "-u", f"{u}.service", "-n", str(n), "--no-pager")
        _, out, err = await self._exec(*args, check=False)
        return (out.strip() or err.strip() or "Записей в журнале нет.")[-MAX_OUT_CHARS:]

    async def control_service(self, unit: str, action: str) -> dict:
        u = _clean_unit(unit)
        act = action.strip().lower()
        if act not in ("start", "stop", "restart", "enable", "disable"):
            raise WorkstationError(f"неизвестное действие со службой: {action}")
        if u in PROTECTED_SERVICES and act in ("stop", "disable"):
            raise WorkstationError(f"службу «{u}» нельзя останавливать или отключать (защищена)")
        if u == "jarvis-core" and act == "restart":
            await self._exec("systemctl", "--user", "--no-block", "restart", "jarvis-core.service")
            return {"ok": True, "unit": u, "action": act}
        extra = ("--now",) if act in ("enable", "disable") else ()
        await self._exec("systemctl", "--user", act, *extra, f"{u}.service", timeout=15.0)
        return {"ok": True, "unit": u, "action": act}

    async def create_service(
        self,
        unit: str,
        exec_start: str,
        workdir: str = "",
        description: str = "",
        autostart: bool = True,
    ) -> dict:
        u = unit.strip().removesuffix(".service")
        if not NEW_SERVICE_RE.match(u) or u in PROTECTED_SERVICES or u.startswith("jarvis-"):
            raise WorkstationError(
                "имя новой службы должно состоять из латинских букв, цифр, дефисов (2–49 знаков) и не начинаться с jarvis-"
            )
        cmd = exec_start.strip()
        if not cmd or any(ord(c) < 32 for c in cmd):
            raise WorkstationError("укажите команду запуска exec_start в одну строку")
        try:
            argv = shlex.split(cmd)
        except ValueError as e:
            raise WorkstationError(f"некорректные кавычки в команде: {e}") from e
        if not argv:
            raise WorkstationError("пустая команда exec_start")
        exe = Path(argv[0]).expanduser()
        resolved_exe = str(exe.resolve()) if exe.is_file() else shutil.which(argv[0])
        if not resolved_exe:
            raise WorkstationError(f"программа не найдена: {argv[0]}")
        argv[0] = resolved_exe

        wd_line = ""
        if workdir.strip():
            wd = Path(workdir.strip()).expanduser().resolve()
            if not wd.is_dir():
                raise WorkstationError(f"рабочая папка не существует: {wd}")
            wd_line = f"WorkingDirectory={wd}\n"

        desc = " ".join((description or f"Пользовательская служба {u}").split())[:120]
        unit_dir = Path.home() / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit_path = unit_dir / f"{u}.service"
        content = (
            f"[Unit]\n"
            f"Description={desc}\n"
            f"After=network-online.target\n\n"
            f"[Service]\n"
            f"Type=simple\n"
            f"{wd_line}"
            f"ExecStart={shlex.join(argv)}\n"
            f"Restart=on-failure\n"
            f"RestartSec=3\n\n"
            f"[Install]\n"
            f"WantedBy=default.target\n"
        )
        unit_path.write_text(content, encoding="utf-8")
        await self._exec("systemctl", "--user", "daemon-reload")
        if autostart:
            await self._exec("systemctl", "--user", "enable", "--now", f"{u}.service", timeout=15.0)
        return {"ok": True, "unit": u, "file": str(unit_path), "started": autostart}

    async def remove_service(self, unit: str) -> dict:
        u = _clean_unit(unit)
        if u in PROTECTED_SERVICES or u.startswith("jarvis-"):
            raise WorkstationError(f"службу «{u}» удалять нельзя")
        unit_path = Path.home() / ".config" / "systemd" / "user" / f"{u}.service"
        if not unit_path.is_file():
            raise WorkstationError(f"файл пользовательской службы не найден: {unit_path}")
        with contextlib.suppress(WorkstationError):
            await self._exec("systemctl", "--user", "disable", "--now", f"{u}.service", check=False)
        unit_path.unlink(missing_ok=True)
        await self._exec("systemctl", "--user", "daemon-reload")
        return {"ok": True, "unit": u}

    # ── 4. Безопасный поиск в терминале ──────────────────────────────────────

    def _allowed_roots(self, custom_path: str = "") -> list[Path]:
        roots = [r.resolve() for r in self.search_roots if r.is_dir()]
        if not roots:
            proj = (Path.home() / "projects").resolve()
            if proj.is_dir():
                roots.append(proj)
        if custom_path.strip():
            cand = Path(custom_path.strip()).expanduser().resolve()
            if not any(cand == r or cand.is_relative_to(r) for r in roots):
                raise WorkstationError(
                    "поиск разрешён только внутри рабочих папок (" + ", ".join(map(str, roots)) + ")"
                )
            if not cand.exists():
                raise WorkstationError(f"путь не найден: {cand}")
            return [cand]
        return roots

    async def terminal_search(self, kind: str, query: str = "", path: str = "") -> dict:
        k = kind.strip().lower()
        q = query.strip()

        if k == "processes":
            _, out, _ = await self._exec("ps", "-eo", "pid,pcpu,pmem,rss,comm,args", "--sort=-rss", check=False)
            lines = out.splitlines()
            header = lines[0] if lines else "PID %CPU %MEM RSS COMMAND"
            body = lines[1:]
            if q:
                low = q.lower()
                body = [ln for ln in body if low in ln.lower()]
            shown = "\n".join([header, *body[:35]])
            return {"kind": k, "count": len(body), "output": shown[:MAX_OUT_CHARS] or "Совпадений нет."}

        if k == "ports":
            _, out, _ = await self._exec("ss", "-tulnp", check=False)
            lines = out.splitlines()
            header = lines[0] if lines else ""
            body = lines[1:]
            if q:
                low = q.lower()
                body = [ln for ln in body if low in ln.lower()]
            shown = "\n".join(([header] if header else []) + body[:40])
            return {"kind": k, "count": len(body), "output": shown[:MAX_OUT_CHARS] or "Активных портов по запросу нет."}

        if k == "logs":
            args = ["journalctl", "--user", "-n", "60", "--no-pager"]
            if q:
                args += ["--grep", q, "--case-sensitive=false"]
            _, out, err = await self._exec(*args, check=False)
            txt = (out.strip() or err.strip() or "Совпадений в журнале нет.")[-MAX_OUT_CHARS:]
            return {"kind": k, "count": len(txt.splitlines()), "output": txt}

        if k == "files":
            if not q:
                raise WorkstationError("для поиска файлов укажите query (часть имени файла)")
            roots = self._allowed_roots(path)
            low_terms = q.lower().split()
            found: list[str] = []

            def scan() -> list[str]:
                for root in roots:
                    for dirpath, dirnames, filenames in os.walk(root):
                        dirnames[:] = [
                            d for d in dirnames
                            if not d.startswith(".") and d not in ("node_modules", "venv", "target", "__pycache__")
                        ]
                        for fn in filenames:
                            if fn.startswith(".env"):
                                continue
                            low_fn = fn.lower()
                            if all(t in low_fn for t in low_terms):
                                found.append(str(Path(dirpath) / fn))
                                if len(found) >= 60:
                                    return found
                return found

            hits = await asyncio.to_thread(scan)
            return {"kind": k, "count": len(hits), "output": "\n".join(hits) or "Файлы не найдены."}

        if k == "text":
            if not q:
                raise WorkstationError("для поиска по тексту укажите строку query")
            roots = self._allowed_roots(path)
            if shutil.which("rg"):
                args = [
                    "rg", "--line-number", "--no-heading", "--color=never", "--smart-case",
                    "--max-count=20", "--max-columns=200",
                    "--glob=!.env*", "--glob=!.git/**", "--glob=!node_modules/**", "--glob=!.venv/**",
                    "--", q, *map(str, roots),
                ]
            else:
                args = [
                    "grep", "-rnI", "--exclude=.env*", "--exclude-dir=.git",
                    "--exclude-dir=node_modules", "--exclude-dir=.venv", "--exclude-dir=target",
                    "--", q, *map(str, roots),
                ]
            _, out, _ = await self._exec(*args, timeout=8.0, check=False)
            lines = out.splitlines()[:60]
            return {"kind": k, "count": len(lines), "output": "\n".join(lines)[:MAX_OUT_CHARS] or "Совпадений в тексте нет."}

        raise WorkstationError(f"неизвестный режим поиска «{kind}»: нужны processes, ports, text, files или logs")

    # ── Единая точка вызова для VoiceRouter и Brain ──────────────────────────

    async def call(self, name: str, args: dict, *, channel: str = "app", by_owner: bool = False) -> str:
        if name == "pc_browser_tabs":
            act = str(args.get("action") or "list").strip().lower()
            if act == "list":
                res = await self.list_tabs()
                tabs = res["tabs"]
                if not tabs:
                    hint = (
                        " (подключите расширение extensions/jarvis-tabs в Chrome, чтобы видеть все вкладки)"
                        if res["mode"] == "basic" else ""
                    )
                    return f"Открытых вкладок не видно{hint}."
                lines = [
                    f"[{t['id']}] {'🔊 ' if t.get('audible') else ''}{'* ' if t.get('active') else ''}"
                    f"{t['title'] or '(без заголовка)'}" + (f" — {t['url']}" if t.get("url") else "")
                    for t in tabs[:30]
                ]
                return f"Вкладки ({len(tabs)}, режим {res['mode']}):\n" + "\n".join(lines)
            if act == "open":
                r = await self.open_tab(str(args.get("url") or ""))
                return f"Открыл вкладку: {r['url']}"
            if act == "close":
                r = await self.close_tabs(str(args.get("tab_id") or ""), str(args.get("query") or ""))
                return "Закрыл вкладки: " + ", ".join(r["closed"][:5])
            if act in ("activate", "reload"):
                r = await self.activate_tab(
                    str(args.get("tab_id") or ""), str(args.get("query") or ""), reload=(act == "reload"),
                )
                return ("Обновил вкладку: " if act == "reload" else "Переключил на вкладку: ") + r["tab"]
            if act == "read":
                r = await self.read_tab(
                    str(args.get("tab_id") or ""), str(args.get("query") or ""), str(args.get("url") or ""),
                )
                head = f"Вкладка: {r['title'] or '(без заголовка)'}\nURL: {r['url']}\n"
                if r.get("selection"):
                    head += f"\nВыделенный фрагмент:\n{r['selection']}\n"
                body = r.get("text") or "(текст на странице пуст или недоступен)"
                return head + "\nТекст страницы:\n" + body[:8000]
            if act == "sessions":
                items = self.list_tab_sessions()
                if not items:
                    return "Сохранённых сессий вкладок пока нет."
                return "Сохранённые сессии вкладок:\n" + "\n".join(
                    f"- {s['name']}: вкладок {len(s['tabs'])}" for s in items
                )
            if act == "save_session":
                r = await self.save_tab_session(
                    str(args.get("session") or ""),
                    str(args.get("query") or ""),
                    bool(args.get("close_saved")),
                )
                extra = f", закрыто {r['closed']}" if r["closed"] else ""
                return f"Сохранил сессию «{r['name']}» (вкладок: {r['count']}{extra})."
            if act == "restore_session":
                r = await self.restore_tab_session(str(args.get("session") or ""))
                return f"Восстановил сессию «{r['name']}» (открыто вкладок: {r['opened']})."
            if act == "delete_session":
                r = self.delete_tab_session(str(args.get("session") or ""))
                return f"Удалил сессию вкладок «{r['name']}»."
            raise WorkstationError(
                "pc_browser_tabs: action должен быть list, open, close, activate, reload, read, "
                "sessions, save_session, restore_session или delete_session"
            )

        if name == "pc_apps":
            act = str(args.get("action") or "running").strip().lower()
            q = str(args.get("query") or "")
            if act == "running":
                apps = self.running_apps()
                if q.strip():
                    low = q.strip().lower()
                    apps = [a for a in apps if low in a["name"].lower() or low in a["key"].lower()]
                if not apps:
                    return "Подходящих запущенных приложений нет."
                return "Запущенные приложения:\n" + "\n".join(
                    f"- {a['name']} ({a['key']}): {a['mem_mb']} МБ, процессов {a['procs']}" for a in apps[:25]
                )
            if act == "installed":
                apps = self.installed_apps(q)
                if not apps:
                    return f"Установленных приложений по запросу «{q}» не найдено."
                return "Установленные приложения:\n" + "\n".join(
                    f"- {a['name']} ({a['id']})" + (f" — {a['comment']}" if a["comment"] else "") for a in apps[:25]
                )
            if act == "launch":
                r = self.launch_app(q)
                return f"Запустил приложение: {r['name']}."
            if act == "close":
                r = self.close_app(q)
                return f"Закрыл приложение: {r['name']}."
            raise WorkstationError("pc_apps: action должен быть running, installed, launch или close")

        if name == "pc_services":
            act = str(args.get("action") or "list").strip().lower()
            scope = str(args.get("scope") or "user")
            unit = str(args.get("unit") or "")
            if act == "list":
                svcs = await self.list_services(scope=scope, query=str(args.get("query") or unit))
                if not svcs:
                    return "Служб по запросу не найдено."
                return f"Службы ({scope}):\n" + "\n".join(
                    f"- {s['unit']}: {s['active']} ({s['sub']})"
                    + (", автозапуск" if s["enabled"] else "")
                    + f" — {s['description']}"
                    for s in svcs[:30]
                )
            if act == "logs":
                return await self.service_logs(unit, scope=scope)
            if act in ("start", "stop", "restart", "enable", "disable"):
                if act in ("stop", "disable") and not by_owner and self.confirm is not None:
                    if not await self.confirm.ask(
                        f"Служба {unit}: выполнить {act}?", "Запрошено ассистентом.", channel=channel,
                    ):
                        raise WorkstationError("владелец отменил остановку службы")
                r = await self.control_service(unit, act)
                ru = {"start": "запущена", "stop": "остановлена", "restart": "перезапущена",
                      "enable": "включена в автозапуск и запущена", "disable": "выключена"}[act]
                return f"Служба {r['unit']} {ru}."
            if act == "create":
                exec_start = str(args.get("exec_start") or "")
                workdir = str(args.get("workdir") or "")
                desc = str(args.get("description") or "")
                if not by_owner:
                    if self.confirm is None:
                        raise WorkstationError("создание службы требует подтверждения владельца")
                    details = f"Команда: {exec_start}\nПапка: {workdir or 'по умолчанию'}\nОписание: {desc or unit}"
                    if not await self.confirm.ask(f"Создать и запустить службу «{unit}»?", details, channel=channel):
                        raise WorkstationError("владелец не подтвердил создание службы")
                r = await self.create_service(unit, exec_start, workdir, desc, autostart=True)
                return f"Служба {r['unit']} создана ({r['file']}) и запущена."
            if act == "remove":
                if not by_owner:
                    if self.confirm is None or not await self.confirm.ask(
                        f"Удалить пользовательскую службу «{unit}»?", "", channel=channel,
                    ):
                        raise WorkstationError("владелец не подтвердил удаление службы")
                r = await self.remove_service(unit)
                return f"Пользовательская служба {r['unit']} удалена."
            raise WorkstationError("pc_services: неизвестное действие")

        if name == "pc_terminal_search":
            res = await self.terminal_search(
                str(args.get("kind") or "processes"),
                str(args.get("query") or ""),
                str(args.get("path") or ""),
            )
            return res["output"]

        raise WorkstationError(f"неизвестный инструмент рабочей станции: {name}")
