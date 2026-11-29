"""Тесты управления рабочей станцией (`jarvis/workstation.py`):
- вкладки браузера через живой WebSocket-мост `/browser/ws` (список, открытие, переключение, закрытие по слову);
- приложения ПК (.desktop с русскими синонимами и защита системных процессов от закрытия);
- службы systemd (просмотр user/system, логи, старт/рестарт, защита jarvis-core/pipewire, создание и удаление новых служб);
- безопасный поиск в терминале (processes, ports, files, text с исключением .env-файлов).
"""
from __future__ import annotations

import asyncio
import importlib
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jarvis.workstation import Workstation, WorkstationError, _strip_exec_codes, is_read_only

OWNER = {"Authorization": "Bearer t0k"}


def test_strip_exec_codes_and_read_only_classification():
    assert _strip_exec_codes('env BAMF_DESKTOP_FILE_HINT=/var/x /usr/bin/google-chrome-stable %U') == [
        "/usr/bin/google-chrome-stable",
    ]
    assert is_read_only("pc_apps", {"action": "running"}) is True
    assert is_read_only("pc_apps", {"action": "launch"}) is False
    assert is_read_only("pc_services", {"action": "logs"}) is True
    assert is_read_only("pc_services", {"action": "restart"}) is False
    assert is_read_only("pc_terminal_search", {"kind": "ports"}) is True


def test_desktop_aliases_and_protected_apps(tmp_path, monkeypatch):
    desk_dir = tmp_path / "applications"
    desk_dir.mkdir()
    (desk_dir / "org.telegram.desktop.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Telegram Desktop\nName[ru]=Телеграм\nExec=/usr/bin/echo %u\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("jarvis.workstation.DESKTOP_DIRS", (desk_dir,))

    ws = Workstation()
    found = ws.installed_apps("телега")
    assert len(found) == 1 and found[0]["id"] == "org.telegram.desktop"

    # Защищённый процесс (сам Jarvis или gnome-shell) закрыть нельзя
    monkeypatch.setattr(ws, "running_apps", lambda: [
        {"key": "jarvis-app", "name": "Jarvis", "pid": 999999, "pids": [999999], "procs": 1, "mem_mb": 120, "protected": True},
    ])
    with pytest.raises(WorkstationError, match="нельзя остановить"):
        ws.close_app("jarvis")


def test_services_list_control_create_remove_and_confirm_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cmds: list[tuple[str, ...]] = []

    async def fake_exec(*args: str, timeout: float = 6.0, check: bool = True):
        cmds.append(args)
        if "list-units" in args:
            return 0, json.dumps([
                {"unit": "jarvis-core.service", "load": "loaded", "active": "active", "sub": "running", "description": "Jarvis Core"},
                {"unit": "jarvis-stt.service", "load": "loaded", "active": "inactive", "sub": "dead", "description": "Jarvis STT"},
            ]), ""
        if "list-unit-files" in args:
            return 0, json.dumps([
                {"unit_file": "jarvis-core.service", "state": "enabled"},
            ]), ""
        if args[0] == "journalctl":
            return 0, "Nov 29 18:00 jarvis-core: started OK", ""
        return 0, "", ""

    ws = Workstation(runner=fake_exec)
    svcs = asyncio.run(ws.list_services("user"))
    assert [s["unit"] for s in svcs] == ["jarvis-core", "jarvis-stt"]
    assert "started OK" in asyncio.run(ws.service_logs("jarvis-core"))

    # Останавливать jarvis-core или pipewire запрещено
    with pytest.raises(WorkstationError, match="защищена"):
        asyncio.run(ws.control_service("jarvis-core", "stop"))
    with pytest.raises(WorkstationError, match="защищена"):
        asyncio.run(ws.control_service("pipewire", "disable"))

    # Создание и удаление новой пользовательской службы ~/.config/systemd/user/demo-bot.service
    created = asyncio.run(ws.create_service("demo-bot", "python3 -m http.server 8099", str(tmp_path), "Demo HTTP"))
    unit_file = Path(created["file"])
    assert unit_file.is_file() and "http.server 8099" in unit_file.read_text(encoding="utf-8")
    assert ("systemctl", "--user", "daemon-reload") in cmds
    assert ("systemctl", "--user", "enable", "--now", "demo-bot.service") in cmds

    # Вызов create от имени ИИ без подтверждения владельца отклоняется
    with pytest.raises(WorkstationError, match="подтверждения"):
        asyncio.run(ws.call("pc_services", {"action": "create", "unit": "other-bot", "exec_start": "python3 -V"}, by_owner=False))

    asyncio.run(ws.remove_service("demo-bot"))
    assert not unit_file.exists()


def test_terminal_search_modes_and_env_secret_exclusion(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".env").write_text("SUPER_SECRET_TOKEN=12345\n", encoding="utf-8")
    (proj / ".env.local").write_text("SUPER_SECRET_TOKEN=67890\n", encoding="utf-8")
    (proj / "main.py").write_text("def run_server():\n    return 'SUPER_SECRET_TOKEN_REF'\n", encoding="utf-8")

    ws = Workstation(search_roots=(proj,))

    files_res = asyncio.run(ws.terminal_search("files", "env"))
    assert ".env" not in files_res["output"]

    txt_res = asyncio.run(ws.terminal_search("text", "SUPER_SECRET_TOKEN"))
    assert "main.py" in txt_res["output"]
    assert "12345" not in txt_res["output"] and "67890" not in txt_res["output"]

    with pytest.raises(WorkstationError, match="разрешён только внутри"):
        asyncio.run(ws.terminal_search("files", "passwd", path="/etc"))


def test_browser_extension_ws_bridge_and_rest_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_PC_CONTROL", "1")
    monkeypatch.setenv("JARVIS_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        with client.websocket_connect("/browser/ws") as ext_ws:
            ext_ws.send_json({"type": "auth", "token": "t0k"})
            assert ext_ws.receive_json() == {"type": "hello"}
            ext_ws.send_json({
                "type": "tabs",
                "tabs": [
                    {"id": 101, "windowId": 1, "title": "YouTube — Музыка", "url": "https://www.youtube.com/watch?v=1", "active": False, "audible": True},
                    {"id": 102, "windowId": 1, "title": "GitHub", "url": "https://github.com/", "active": True, "audible": False},
                ],
            })

            # Имитируем фоновый обработчик команд в расширении браузера
            received_cmds: list[dict] = []
            stop_flag = threading.Event()

            def ext_worker():
                while not stop_flag.is_set():
                    msg = ext_ws.receive_json()
                    if msg.get("type") == "cmd":
                        received_cmds.append(msg)
                        if msg["action"] == "close":
                            ext_ws.send_json({
                                "type": "tabs",
                                "tabs": [{"id": 102, "windowId": 1, "title": "GitHub", "url": "https://github.com/", "active": True, "audible": False}],
                            })
                        ext_ws.send_json({"type": "result", "id": msg["id"], "data": {"ok": True}})
                        if msg["action"] == "close":
                            break

            worker = threading.Thread(target=ext_worker, daemon=True)
            worker.start()

            tabs_resp = client.get("/pc/tabs", headers=OWNER).json()
            assert tabs_resp["mode"] == "extension" and len(tabs_resp["tabs"]) == 2

            close_resp = client.post("/pc/tabs", headers=OWNER, json={"action": "close", "query": "youtube"})
            assert close_resp.status_code == 200 and close_resp.json()["closed"] == ["YouTube — Музыка"]
            stop_flag.set()
            worker.join(timeout=2.0)

            assert any(c["action"] == "close" and c["tab_ids"] == [101] for c in received_cmds)
