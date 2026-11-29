"""Обёртка jarvis/bin/code-cli: чистит окружение, пишет cli.pid, отдельная сессия, отказ без настроек.

Вместо настоящего CLI подставляется /usr/bin/env (печатает окружение) или python (печатает pid и сессию).
Окружение для запуска собирается с нуля: настоящие ключи процесса тестов сюда не попадают.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

WRAPPER = Path(__file__).resolve().parent.parent / "jarvis" / "bin" / "code-cli"
SECRETS = ("HASS_TOKEN", "GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN", "DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK",
           "JARVIS_API_TOKEN", "NOTION_TOKEN", "YANDEX_SPEECHKIT_API_KEY", "XDG_RUNTIME_DIR", "DISPLAY",
           "JARVIS_CLAUDE_BIN")


def polluted(run_dir, binary="/usr/bin/env", **extra):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(run_dir), "LANG": "C.UTF-8",
           "ANTHROPIC_API_KEY": "sk-dummy", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1",
           "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "BASH_MAX_TIMEOUT_MS": "600000",
           "JARVIS_RUN_DIR": str(run_dir), "JARVIS_CLAUDE_BIN": binary}
    env.update({k: "dummy" for k in SECRETS if k not in env})
    env.update(extra)
    return env


def run(env, *args):
    return subprocess.run([str(WRAPPER), *args], env=env, capture_output=True, text=True, timeout=30)


def parse(stdout):
    return dict(line.split("=", 1) for line in stdout.splitlines() if "=" in line)


def test_executable_with_isolated_shebang():
    assert os.access(WRAPPER, os.X_OK)
    assert WRAPPER.read_text().splitlines()[0] == "#!/usr/bin/python3 -I"


def test_strips_secrets_and_keeps_cli_env(tmp_path):
    out = run(polluted(tmp_path))
    assert out.returncode == 0, out.stderr
    env = parse(out.stdout)
    for key in SECRETS:
        assert key not in env
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["ANTHROPIC_API_KEY"] == "sk-dummy"
    assert env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"
    assert env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert env["BASH_MAX_TIMEOUT_MS"] == "600000"
    assert env["JARVIS_RUN_DIR"] == str(tmp_path)
    assert set(env) <= {"PATH", "HOME", "LANG", "ANTHROPIC_API_KEY", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB",
                        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "BASH_MAX_TIMEOUT_MS", "JARVIS_RUN_DIR"}
    assert (tmp_path / "cli.pid").read_text().strip().isdigit()


def test_lookalike_names_are_dropped(tmp_path):
    """Совпадение всего имени, а не начала: PATHX и CLAUDE_lower не проходят."""
    out = run(polluted(tmp_path, PATHX="1", HOMEDIR="1", CLAUDE_lower="1", MY_ANTHROPIC_API_KEY="1"))
    env = parse(out.stdout)
    assert not {"PATHX", "HOMEDIR", "CLAUDE_lower", "MY_ANTHROPIC_API_KEY"} & set(env)


def test_passes_arguments(tmp_path):
    out = run(polluted(tmp_path), "MARKER=from-argv")
    assert parse(out.stdout)["MARKER"] == "from-argv"


def test_pid_is_the_cli_and_it_leads_its_session(tmp_path):
    """После execve pid тот же: в cli.pid — pid самого CLI, и он лидер новой сессии (killpg по нему)."""
    probe = "import os; print(os.getpid(), os.getsid(0), os.getpgrp())"
    out = run(polluted(tmp_path, binary=sys.executable), "-c", probe)
    assert out.returncode == 0, out.stderr
    pid, sid, pgrp = map(int, out.stdout.split())
    assert pid == sid == pgrp
    assert int((tmp_path / "cli.pid").read_text()) == pid


def test_planted_symlink_is_replaced_not_followed(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("не трогать")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "cli.pid").symlink_to(victim)
    out = run(polluted(run_dir))
    assert out.returncode == 0, out.stderr
    assert victim.read_text() == "не трогать"
    assert not (run_dir / "cli.pid").is_symlink()
    assert (run_dir / "cli.pid").read_text().strip().isdigit()


@pytest.mark.parametrize("change", [
    {"JARVIS_CLAUDE_BIN": None},
    {"JARVIS_CLAUDE_BIN": ""},
    {"JARVIS_CLAUDE_BIN": "env"},
    {"JARVIS_CLAUDE_BIN": "/nonexistent/claude"},
    {"JARVIS_CLAUDE_BIN": "/usr/bin"},
    {"JARVIS_RUN_DIR": None},
    {"JARVIS_RUN_DIR": ""},
    {"JARVIS_RUN_DIR": "/nonexistent/run"},
])
def test_fails_closed(tmp_path, change):
    env = polluted(tmp_path)
    for key, value in change.items():
        if value is None:
            env.pop(key)
        else:
            env[key] = value
    out = run(env)
    assert out.returncode == 2
    assert out.stderr.startswith("code-cli: ")
    assert out.stdout == ""
    assert not (tmp_path / "cli.pid").exists()


def test_not_executable_binary_refused(tmp_path):
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\necho ran\n")
    fake.chmod(0o644)
    out = run(polluted(tmp_path, binary=str(fake)))
    assert out.returncode == 2
    assert "ran" not in out.stdout
