"""Правила для Claude Code в проектах: какие пути и команды агенту доступны, что идёт в коммит."""
import os
import shlex
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from jarvis import codepolicy as cp
from jarvis.codepolicy import (Ctx, Hit, R_GIT, R_INSTALL, R_NET, R_OTHER, R_SYS, SECRET_NAME, bash_verdict,
                               core_protected, package_scripts, path_verdict, scan_secrets, ship_filter,
                               updated_input)

TEST_CMD = "echo start && ./scripts/test.sh --all"
BUILD_CMD = "cd app && ./node_modules/.bin/vite build"


@pytest.fixture
def ctx(tmp_path):
    """Рабочая копия с файлом .git, ссылками на зависимости (.venv, node_modules) и файлом снаружи."""
    wt = tmp_path / "wt"
    for d in ("src", "app", "tests", "scripts", ".github/workflows", "sub"):
        (wt / d).mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /elsewhere\n")
    (wt / "src" / "main.py").write_text("print(1)\n")
    (wt / ".env.example").write_text("X=\n")
    (wt / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
    deps = tmp_path / "repo" / "node_modules"
    (deps / ".bin").mkdir(parents=True)
    (deps / ".bin" / "vitest").write_text("#!/bin/sh\n")
    (deps / "pkg").mkdir()
    (deps / "pkg" / "index.js").write_text("")
    (wt / "node_modules").symlink_to(deps)
    venv = tmp_path / "repo" / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_text("")
    (wt / ".venv").symlink_to(venv)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s")
    (wt / "out_link").symlink_to(outside / "secret.txt")
    (wt / "out_dir").symlink_to(outside)
    (wt / "git_link").symlink_to(wt / ".git")
    return Ctx(wt=wt, ro_roots=(deps, venv), python=str(venv / "bin" / "python"), test_cmd=TEST_CMD,
               build_cmd=BUILD_CMD, scripts=frozenset({"build", "test", "lint"}))


def ok(ctx, command, **extra):
    v = bash_verdict({"command": command, **extra}, ctx)
    assert v.allow, (command, v.reason)
    return v


def denied(ctx, command, **extra):
    v = bash_verdict({"command": command, **extra}, ctx)
    assert not v.allow, (command, v.command)
    assert v.reason and v.reason != "команда не разобрана", (command, v.reason)   # отказ по правилу, а не по сбою
    return v


# ── Bash: разрешено ─────────────────────────────────────────────────────────────────────────────────

def test_git_status_rewritten_keys_kept_timeout_clamped(ctx):
    v = ok(ctx, "git status")
    assert v.command == "git --no-optional-locks status"
    inp = {"command": "git status", "description": "статус", "timeout": 5_000_000}
    out = updated_input(inp, v.command)
    assert out == {"command": "git --no-optional-locks status", "description": "статус", "timeout": 900000}
    assert inp["command"] == "git status"   # исходный словарь не тронут
    assert updated_input({"command": "x"}, "y")["timeout"] == 300000
    assert updated_input({"command": "x", "timeout": "abc"}, "y")["timeout"] == 300000
    assert updated_input({"command": "x", "timeout": 1000}, "y")["timeout"] == 1000


def test_allowed_with_rewrite(ctx):
    py = shlex.quote(ctx.python)
    cases = {
        "python -m pytest -q 2>&1 | tail -40": f"{py} -m pytest -q 2>&1 | tail -40",
        "npx vitest run": "npx --no-install vitest run",
        "pytest -x": f"{py} -m pytest -x",
        "cargo test": "cargo test --offline",
        "cd app && npx vitest run": "cd app && npx --no-install vitest run",
        ".venv/bin/python -m pytest -q tests": f"{py} -m pytest -q tests",
        "python3 -m pytest -p no:cacheprovider tests/test_x.py::test_a": f"{py} -m pytest -p no:cacheprovider tests/test_x.py::test_a",
        "git diff HEAD~1 --stat": "git --no-optional-locks diff 'HEAD~1' --stat",
        "git log --oneline -5 2>/dev/null": "git --no-optional-locks log --oneline -5 2>/dev/null",
        "git branch --show-current": "git --no-optional-locks branch --show-current",
        "mypy src": f"{py} -m mypy src",
        "ruff check src": f"{py} -m ruff check src",
        "python scripts/gen.py --out x": f"{py} scripts/gen.py --out x",
        "cargo test -- --nocapture": "cargo test --offline -- --nocapture",
    }
    for command, expected in cases.items():
        assert ok(ctx, command).command == expected, command


@pytest.mark.parametrize("command", [
    "cd app && npm test",
    "npm run build",
    TEST_CMD,
    f"  {TEST_CMD}  ",
    BUILD_CMD,
    "grep -rn foo src | head",
    "ls > out.txt",
    "ls -la >> logs/out.txt 2>&1",
    "cat .env.example",
    "sed -n '1,20p' src/main.py",
    "sed -n '/def /p' src/main.py",
    "sed 's/a/b/g' src/main.py",
    "find . -name '*.py' -type f",
    "echo '$HOME' && printf '%s' x",
    "mkdir -p build/out && touch build/out/x",
    "cp src/main.py src/copy.py && mv src/copy.py .",
    "rm -rf build",
    "cat node_modules/pkg/index.js",
    "npx --no-install vitest run",
    "npm test -- --run",
    "wc -l src/main.py; head -n 5 src/main.py || true",
    "grep -rn 'import os' . --include='*.py'",
    "cd src && cat main.py",
    "cargo build --offline",
    "go test ./...",
    "make test lint",
    "node scripts/build.js",
    "test -f src/main.py && echo есть",
    "diff src/main.py src/main.py",
    "ls -la >/dev/null",
    "echo x>&2",
    "grep -rn foo . --exclude-dir=.git --exclude='*.min.js'",
    "find . -path ./.git -prune -o -name '*.py' -print",
])
def test_bash_allowed(ctx, command):
    ok(ctx, command)


def test_pinned_command_is_unchanged(ctx):
    v = ok(ctx, TEST_CMD)
    assert v.command is None and v.reason == ""


def test_no_pinned_python_keeps_python(ctx):
    plain = replace(ctx, python=None)
    assert ok(plain, "python -m pytest -q").command is None
    assert ok(plain, "pytest -q").command is None
    assert ok(plain, "git status").command == "git --no-optional-locks status"


# ── Bash: запрещено ─────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("command", [
    # из спецификации
    "git push", "git commit -m x", "git -c x=y status", "git --git-dir=x log", "pytest && git push",
    "GIT_DIR=x git status", "sh -c 'ls'", "bash -c 'ls'", "python -c 'print(1)'", "echo $(id)", "echo `id`",
    "cat .env", "cat ~/.ssh/id_ed25519", "echo x > ../x", "echo x > .git", "env", "npm install",
    "pip install requests", "uv add httpx", "npx cowsay", "curl https://example.com", "docker ps", "sudo ls",
    "rm -rf ~", "rm .git", "ls\nrm -rf /", TEST_CMD + " --evil", "pytest -p evil", "nohup x &",
    # git: лишние пробелы, -C, пути к git, опасные ключи
    "git  push", "git -C . push", "git -C . status", "/usr/bin/git push", "git --work-tree=/ status",
    "git log --output=/tmp/x", "git diff --no-index /etc/passwd x", "git diff --ext-diff", "git show --textconv x",
    "git grep -Ocat foo", "git blame --contents=/etc/passwd x", "git branch -D main", "git branch",
    "git stash", "git reset --hard", "git clean -fdx", "git checkout -- .", "git fetch", "git config user.name x",
    "git worktree list", "git -p log", "git ls-files --exclude-from=/etc/x",
    # установки
    "python3 -m pip install x", "python -m venv v", "npm exec cowsay", "npx -y cowsay", "npx --yes cowsay",
    "npx -p cowsay cowsay", "npm i", "npm ci", "pnpm add x", "pnpm dlx x", "yarn", "yarn add x", "bun install",
    "cargo install ripgrep", "go get x", "apt install x", "brew install x", "conda install x", "poetry add x",
    "npx ../evil", "npx /usr/bin/id",
    # npm: только test и run <скрипт>
    "npm run evil", "npm test --script-shell=/bin/sh", "npm --prefix / test", "npm start", "yarn build",
    # python
    "python", "python -", "python -i", "python -W ignore x.py", "python ../evil.py", "python /tmp/x.py",
    "python -m http.server", "python -cprint(1)", "python3 -I -c x", "python3.15 -m pytest", "/usr/bin/python3 x.py",
    "python -m pytest --rootdir=/tmp", "pytest -c /tmp/x.ini", "pytest --basetemp=/tmp/x", "pytest --basetemp=.",
    "pytest -o addopts=-pevil", "pytest -qpevil", "pytest -pevil", "pytest --pdbcls=x:y", "pytest ../outside",
    "pytest --junitxml=/tmp/r.xml", "mypy --install-types", "mypy --python-executable=/x", "ruff check --fix ../x",
    "ruff server", "pytest -p",
    # find, sed
    "find . -exec cat '{}' ';'", "find . -delete", "find / -name x", "find -L . -name x", "find . -fprint /tmp/x",
    "find .. -name x", "find . -execdir id ';'",
    "sed -i 's/a/b/' src/main.py", "sed -n '1e id' src/main.py", "sed -n 'w out' src/main.py",
    "sed 's/a/b/w out' src/main.py", "sed 's/a/b/e' src/main.py", "sed --in-place=.bak 's/a/b/' src/main.py",
    "sed -ni 's/a/b/' src/main.py", "sed -f evil.sed src/main.py", "sed -n '1,5p' /etc/passwd",
    # перенаправления
    "echo x >/dev/tcp/1.2.3.4/80", "ls >| out.txt", "ls &> /tmp/x", "ls &>> out.txt", "ls 2> /tmp/err",
    "ls 3> out.txt", "ls >&out.txt", "cat < /etc/passwd", "cat <<< x", "cat << EOF", "ls > ", "ls <> x",
    "echo x > .env", "echo x > .env.example", "echo x > .github/workflows/ci.yml", "echo x > node_modules/x",
    "echo x > out_link", "echo x > .claude/settings.json", "echo x > sub/.git/hooks/pre-commit",
    "echo x > .mcp.json",
    # пути
    "cat ./.git/../.git/HEAD", "cat .git", "cat git_link", "cat out_link", "cat out_dir/secret.txt",
    "cat /etc/passwd", "cat ../wt/.env", "head -c 10 /etc/shadow", "cat .ENV", "cat sub/id_ed25519",
    "cat key.pem", "cat credentials-prod.json", "cat '.ｇit/config'", "cat '．git/config'",
    "grep -f /etc/passwd x", "grep --file=/etc/passwd x", "grep -r foo ..", "ls -la ..", "ls /",
    "diff --from-file=/etc/passwd x", "cut -d/ -f1 x", "sort -o /tmp/x src/main.py", "sort -uo out src/main.py",
    "sort --compress-program=sh src/main.py", "rg --pre sh foo", "rg --pre=sh foo", "uniq a b",
    "tail -f log.txt",
    # запись
    "rm -rf .", "rm -rf ./", "rm -rf src/..", "rm -rf /", "mv src .github", "rm -rf .github",
    "touch .github/workflows/x.yml", "cp src/main.py node_modules/x", "rm node_modules", "rm -rf .venv/",
    "cp /etc/passwd src/", "mv src/main.py ../", "cp . .", "mkdir .claude", "touch .env.local",
    # cd
    "cd .. && ls", "cd node_modules && ls", "cd src && cat ../../outside/secret.txt", "cd src && cat ../.env",
    "cd", "cd -", "cd ~", "cd .git && ls", "cd src && cd ..",
    # обёртки и оболочки
    "xargs rm", "env FOO=1 ls", "time ls", "timeout 5 ls", "exec ls", "eval ls", "source x", ". x",
    "ls | sh", "zsh x", "perl -e 1", "busybox sh", "tee out.txt", "ln -s /etc x", "dd if=/dev/zero of=x",
    "chmod +x x", "kill 1", "systemctl --user restart jarvis-core", "./scripts/test.sh",
    # сеть
    "wget x", "gh pr list", "ssh host", "scp a b:", "rsync a b", "nc -l 1", "socat - x", "telnet x",
    # make, cargo, go, node
    "make", "make install", "make -C / test", "make test VAR=1", "cargo +nightly test", "cargo test --config x=y",
    "cargo run", "go test -exec sh ./...", "go build -toolexec=x", "go vet -vettool=x", "go run x.go",
    "go build -o /tmp/x", "node -e 'x'", "node ../x.js", "node", "cargo test --target-dir=/tmp/t",
    "cargo test --manifest-path=../x/Cargo.toml",
    # подстановки, глобы, кавычки
    "cat \"$HOME/.netrc\"", "cat ${HOME}/x", "echo $HOME", "ls *", "cat .e*", "cat {.env,x}", "cat .en[v]",
    "cat ?env", "echo a=~/x", "ls; ;", "ls ||", "ls &&", "; ls", "(ls)", "ls # comment", "ls & ls",
    "ls |& cat", "echo 'x", "echo \"x", "echo x\\", "ls ! x", "! ls", "ls <(true)", "ls >(cat)",
    "echo \"$(id)\"", "echo \"`id`\"", "echo '$(id)'", "a=1", "FOO+=1 ls", "HOME=/tmp ls",
    "ls;;ls", "ls &", "ls 2>&1 &",
    # юникод
    "git push", "ls​; rm -rf /", "ls；curl x", "ɡit push", "ｇｉｔ push",
    "ls\r", "ls\x00", "ls\x1b[31m", "ls rm x", "cat src/main.py‮",
    "ls\\\nrm x",
])
def test_bash_denied(ctx, command):
    denied(ctx, command)


@pytest.mark.parametrize("command,reason", [
    ("git push", R_GIT), ("git -C . push", R_GIT), ("pytest && git push", R_GIT), ("git  commit -am x", R_GIT),
    ("npm install", R_INSTALL), ("pip install x", R_INSTALL), ("uv add x", R_INSTALL),
    ("python3 -m pip install x", R_INSTALL), ("npm exec x", R_INSTALL), ("npx -y x", R_INSTALL),
    ("cargo add x", R_INSTALL), ("go get x", R_INSTALL), ("yarn", R_INSTALL),
    ("curl x", R_NET), ("wget x", R_NET), ("gh api x", R_NET), ("ssh x", R_NET),
    ("sudo ls", R_SYS), ("docker ps", R_SYS), ("bash -c ls", R_SYS), ("nohup ls", R_SYS), ("env", R_SYS),
    ("./run.sh", R_OTHER), ("perlx", R_OTHER), ("tee x", R_OTHER),
])
def test_deny_reason_categories(ctx, command, reason):
    assert denied(ctx, command).reason == reason


def test_install_reason_for_missing_npx_binary(ctx):
    assert R_INSTALL in denied(ctx, "npx cowsay").reason


def test_python_c_is_system(ctx):
    assert R_SYS in denied(ctx, "python -c 'print(1)'").reason


def test_background_and_sandbox_escape_flags(ctx):
    assert "фон" in denied(ctx, "ls", run_in_background=True).reason
    denied(ctx, TEST_CMD, run_in_background=True)   # даже закреплённая команда
    denied(ctx, "ls", dangerouslyDisableSandbox=True)
    ok(ctx, "ls", run_in_background=False, description="список")


def test_bad_input_shapes(ctx):
    for inp in ({}, {"command": ""}, {"command": "   "}, {"command": None}, {"command": ["ls"]}):
        assert not bash_verdict(inp, ctx).allow
    assert not bash_verdict(None, ctx).allow
    assert not bash_verdict({"command": "ls " + "a" * 5000}, ctx).allow


def test_pinned_exact_only(ctx):
    denied(ctx, TEST_CMD + " --evil")
    denied(ctx, TEST_CMD + "; curl x")
    denied(replace(ctx, test_cmd="", build_cmd=""), TEST_CMD)
    assert ok(ctx, BUILD_CMD).command is None


def test_npm_scripts_from_ctx(ctx):
    denied(replace(ctx, scripts=frozenset()), "npm run build")
    ok(ctx, "pnpm run lint")
    ok(ctx, "yarn test")


def test_rewritten_command_requotes_arguments(ctx):
    v = ok(ctx, "git log --format='%h %s' -- 'src/a b.py'")
    assert v.command == "git --no-optional-locks log '--format=%h %s' -- 'src/a b.py'"
    assert shlex.split(v.command)[-1] == "src/a b.py"


# ── path_verdict ────────────────────────────────────────────────────────────────────────────────────

def test_paths_inside_ok(ctx):
    for tool in ("Read", "Edit", "Write"):
        assert path_verdict(tool, {"file_path": "src/main.py"}, ctx) is None
        assert path_verdict(tool, {"file_path": str(ctx.wt / "src" / "new.py")}, ctx) is None
    assert path_verdict("Write", {"file_path": "src/../src/x.py"}, ctx) is None


@pytest.mark.parametrize("raw", ["../x", "../../etc/passwd", "/etc/passwd", "/tmp/x", "~/x", "~", "src/../../x"])
def test_paths_outside_denied(ctx, raw):
    for tool in ("Read", "Edit", "Write"):
        assert path_verdict(tool, {"file_path": raw}, ctx), (tool, raw)


def test_symlink_outside(ctx, tmp_path):
    assert path_verdict("Edit", {"file_path": "out_link"}, ctx)
    assert path_verdict("Read", {"file_path": "out_link"}, ctx)
    assert path_verdict("Read", {"file_path": "out_dir/secret.txt"}, ctx)
    # ссылка на точную цель зависимостей читается, но не правится
    assert path_verdict("Read", {"file_path": "node_modules/pkg/index.js"}, ctx) is None
    assert path_verdict("Edit", {"file_path": "node_modules/pkg/index.js"}, ctx)
    assert path_verdict("Write", {"file_path": "node_modules/new.js"}, ctx)
    # только сама цель, не её родительский репозиторий
    (ctx.wt / "repo_link").symlink_to(tmp_path / "repo")
    (tmp_path / "repo" / "README").write_text("")
    assert path_verdict("Read", {"file_path": "repo_link/README"}, ctx)
    assert path_verdict("Read", {"file_path": str(tmp_path / "repo" / "README")}, ctx)
    assert path_verdict("Read", {"file_path": str(tmp_path / "repo" / "node_modules" / ".bin" / "vitest")}, ctx) is None
    # ссылка внутри копии на .git
    assert path_verdict("Read", {"file_path": "git_link"}, ctx)
    # ссылка с безобидным именем на .env
    (ctx.wt / ".env").write_text("SECRET=1")
    (ctx.wt / "notes.txt").symlink_to(ctx.wt / ".env")
    assert path_verdict("Read", {"file_path": "notes.txt"}, ctx)


@pytest.mark.parametrize("raw", [
    ".git", ".git/config", "./.git/../.git", "./.git/../.git/HEAD", "sub/.git/hooks/pre-commit", "sub/.git",
    "sub/.git/..", ".GIT/config", "．git/config", ".claude/settings.json", ".claude", ".mcp.json",
    "app/.mcp.json", ".env", ".env.local", ".env.production", "app/.env", "id_ed25519", "id_rsa.pub", "key.pem",
    "certs/server.KEY", "store.p12", "credentials.json", "credentials-gcp.json", "session.json", ".netrc",
    ".npmrc", ".pypirc", ".ENV",
])
def test_forbidden_and_secret_names(ctx, raw):
    for tool in ("Read", "Edit", "Write"):
        assert path_verdict(tool, {"file_path": raw}, ctx), (tool, raw)


def test_env_templates_and_workflows(ctx):
    for name in (".env.example", ".env.sample", "app/.env.example"):
        assert path_verdict("Read", {"file_path": name}, ctx) is None
        assert path_verdict("Edit", {"file_path": name}, ctx)
        assert path_verdict("Write", {"file_path": name}, ctx)
    assert path_verdict("Read", {"file_path": ".github/workflows/ci.yml"}, ctx) is None
    assert path_verdict("Edit", {"file_path": ".github/workflows/ci.yml"}, ctx) == cp.R_CI
    assert path_verdict("Write", {"file_path": ".github/workflows/new.yml"}, ctx) == cp.R_CI
    assert path_verdict("Write", {"file_path": ".GitHub/Workflows/new.yml"}, ctx) == cp.R_CI
    assert path_verdict("Write", {"file_path": ".github/dependabot.yml"}, ctx) is None


def test_glob(ctx):
    assert path_verdict("Glob", {"pattern": "**/*.py"}, ctx) is None
    assert path_verdict("Glob", {"pattern": "*.py", "path": "src"}, ctx) is None
    assert path_verdict("Glob", {"pattern": "**/*.js", "path": "node_modules"}, ctx) is None
    for bad in ({"pattern": "/home/**/.env"}, {"pattern": "../**"}, {"pattern": "~/**"}, {"pattern": "src/../../*"},
                {"pattern": "{/etc,src}/*"}, {"pattern": ""}, {"pattern": "*.py", "path": "/home"},
                {"pattern": "*.py", "path": ".."}, {"pattern": "*", "path": ".git"}, {"pattern": ".git/**"},
                {"pattern": "**/.claude/*"}, {"pattern": "{src,.git}/*"}, {"pattern": "**/.mcp.json"}, {}):
        assert path_verdict("Glob", bad, ctx), bad


def test_grep(ctx):
    assert path_verdict("Grep", {"pattern": "x"}, ctx) is None
    assert path_verdict("Grep", {"pattern": "x", "path": "src", "glob": "*.py", "type": "py"}, ctx) is None
    for bad in ({"pattern": "x", "path": "/home/hatboy/.ssh"}, {"pattern": "x", "glob": "../*"},
                {"pattern": "x", "glob": "/etc/*"}, {"pattern": "x", "path": ".env"},
                {"pattern": "x", "path": "out_dir"}, {"pattern": "x", "type": "py; rm"},
                {"pattern": "x", "path": ".git"}):
        assert path_verdict("Grep", bad, ctx), bad


def test_ro_roots_never_ancestors_of_wt(ctx, tmp_path):
    wide = replace(ctx, ro_roots=(*ctx.ro_roots, Path("/"), tmp_path))
    assert path_verdict("Read", {"file_path": "/etc/hostname"}, wide)
    assert path_verdict("Read", {"file_path": str(tmp_path / "outside" / "secret.txt")}, wide)
    assert path_verdict("Read", {"file_path": "node_modules/pkg/index.js"}, wide) is None


def test_missing_and_bad_inputs(ctx):
    assert path_verdict("Read", {}, ctx)
    assert path_verdict("Edit", {"file_path": ""}, ctx)
    assert path_verdict("Write", {"file_path": 5}, ctx)
    assert path_verdict("Read", {"file_path": "src/ma\x00in.py"}, ctx)
    assert path_verdict("Write", {"file_path": "."}, ctx)   # саму копию
    assert path_verdict("WebFetch", {"url": "x"}, ctx) == "инструмент недоступен"
    assert path_verdict("NotebookEdit", {"notebook_path": "x"}, ctx)
    assert path_verdict("Read", None, ctx)


def test_sensitive_project_data(ctx):
    sens = replace(ctx, sensitive=True)
    for name in ("data.db", "x.sqlite3", "people.csv", "dump.sql", "t.parquet", "dumps/a.txt", "tests/fixtures/u.json"):
        assert path_verdict("Read", {"file_path": name}, sens), name
        assert path_verdict("Read", {"file_path": name}, ctx) is None
    assert path_verdict("Read", {"file_path": "src/main.py"}, sens) is None


def test_secret_name_regex():
    for name in (".env", ".env.local", "id_ed25519", "id_rsa.pub", "a.pem", "credentials.json", ".credentials.json",
                 "session.json",
                 ".netrc", ".npmrc", ".pypirc", ".env.EXAMPLE", ".env.example.bak"):
        assert SECRET_NAME.search(name), name
    for name in (".env.example", ".env.sample", "environment.py", "keys.py", "session.py", "README.md"):
        assert not SECRET_NAME.search(name), name


def test_package_scripts(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "package.json").write_text('{"scripts": {"build": "x", "test:unit": "y"}}')
    (tmp_path / "app" / "package.json").write_text('{"scripts": {"lint": "z", "bad name": "q"}}')
    assert package_scripts(tmp_path) == {"build", "test:unit", "lint"}
    assert package_scripts(tmp_path / "nope") == frozenset()
    (tmp_path / "package.json").write_text("not json")
    assert package_scripts(tmp_path) == {"lint"}


# ── ship_filter, scan_secrets, core_protected ───────────────────────────────────────────────────────

@dataclass
class Change:
    path: str
    status: str = "M"
    added: int = 1
    removed: int = 0
    binary: bool = False
    size: int = 100


def test_ship_filter():
    changes = [
        Change("src/main.py"), Change("src/new.py", "??"), Change(".env", "??"), Change("app/.env.local", "??"),
        Change(".claude/settings.json", "??"), Change("sub/.git", "??"), Change(".mcp.json", "??"),
        Change("venv/lib/x.py", "??"), Change("app/node_modules/a/index.js", "??"), Change("pkg/__pycache__/a.pyc", "??"),
        Change("dist/bundle.js", "??"), Change("dist/tracked.js", "M"), Change("build/out.o", "A"),
        Change(".venv", "??"), Change("node_modules", "??"),
        Change("big.txt", "??", size=6 * 1024 * 1024), Change("voice.wav", "??", size=2 * 1024 * 1024),
        Change("small.wav", "??", size=500 * 1024), Change("model.onnx", "M", size=3 * 1024 * 1024),
        Change(".env.example"), Change("build.py", "??"),
    ]
    keep, skipped = ship_filter(changes, deps_links=[".venv", "node_modules"])
    assert [c.path for c in keep] == ["src/main.py", "src/new.py", "dist/tracked.js", "small.wav", ".env.example",
                                      "build.py"]
    by_path = {s["path"]: s for s in skipped}
    assert set(by_path) == {c.path for c in changes} - {c.path for c in keep}
    assert by_path[".env"]["block"] and by_path[".claude/settings.json"]["block"] and by_path["sub/.git"]["block"]
    assert not by_path["venv/lib/x.py"]["block"] and not by_path["big.txt"]["block"]
    assert all(s["reason"] for s in skipped)


def test_ship_filter_accepts_dicts():
    keep, skipped = ship_filter([{"path": "a.py", "status": "M", "size": 1}, {"path": "id_rsa", "status": "??"}])
    assert keep == [{"path": "a.py", "status": "M", "size": 1}]
    assert skipped[0]["path"] == "id_rsa" and skipped[0]["block"]


def fake(*parts):
    return "".join(parts)   # без готовых «секретов» в исходнике теста


def test_scan_secrets():
    files = {
        "a.py": b"x = 1\nKEY = '" + fake("sk-", "ant-", "api03-", "A" * 20).encode() + b"'\n",
        "b.txt": fake("token: gh", "p_", "a" * 36).encode(),
        "c.txt": b"\n\n" + fake("github", "_pat_", "B" * 30).encode(),
        "d.txt": fake("AK", "IA", "ABCDEFGHIJKLMNOP").encode(),
        "e.pem": b"-----BEGIN RSA " + b"PRIVATE KEY-----\nabc\n",
        "f.txt": fake("xo", "xb-", "1234-abcdefgh").encode(),
        "g.txt": b"bot = '" + fake("123456789", ":", "A" * 35).encode() + b"'",
        "h.py": b'password = "' + b"correct horse battery" + b'"\n',
        "i.json": b'{"api_key": "' + b"q" * 20 + b'"}',
        "j.txt": b"hello\nmy value is " + b"known-value-123456" + b" here\n",
        "k.bin": b"\x00\x01binary" + b"openssh-key-v1\x00" + b"\x00" * 10,
        "l.ppk": b"PuTTY-User-Key-File-3: ssh-ed25519\n",
    }
    hits = scan_secrets(files, ["known-value-123456", "short", ""])
    kinds = {(h.file, h.kind) for h in hits}
    assert ("a.py", "anthropic") in kinds and ("b.txt", "github") in kinds and ("c.txt", "github") in kinds
    assert ("d.txt", "aws") in kinds and ("e.pem", "private_key") in kinds and ("f.txt", "slack") in kinds
    assert ("g.txt", "telegram") in kinds and ("h.py", "assignment") in kinds and ("i.json", "assignment") in kinds
    assert ("j.txt", "known") in kinds and ("k.bin", "key_file") in kinds and ("l.ppk", "key_file") in kinds
    assert Hit("a.py", 2, "anthropic") in hits
    assert Hit("c.txt", 3, "github") in hits
    assert Hit("j.txt", 2, "known") in hits
    assert all(h.line == 0 for h in hits if h.file == "k.bin")


def test_scan_secrets_clean():
    files = {
        "a.py": b'import os\ntoken = os.environ["X"]\npassword = os.getenv("P")\nsecret = None\n',
        "b.md": b"Set ANTHROPIC_API_KEY in .env (starts with sk-ant-).\n",
        "c.bin": b"\x00\x01\x02" * 100,
        "d.py": b'TOKEN = ""\nkey = "short"\n',
    }
    assert scan_secrets(files, ["short", "a" * 11]) == []
    # известное значение — в двоичном файле тоже
    assert scan_secrets({"x.bin": b"\x00" + b"known-value-123456"}, ["known-value-123456"]) == [Hit("x.bin", 0, "known")]


def test_core_protected(tmp_path):
    """Решает realpath репозитория, из которого работает ядро, а не id проекта."""
    files = ["jarvis/api.py", "jarvis/coderun.py", "jarvis/codepolicy.py", "jarvis/bin/code-cli",
             ".github/workflows/tests.yml", "./jarvis/agent.py", "jarvis/music.py", "app/src/App.vue",
             "jarvis/sub/api.py", "tests/test_api.py"]
    core = Path(__file__).resolve().parent.parent
    assert cp.CORE_REPO == os.path.realpath(core)
    assert core_protected(core, files) == ["jarvis/api.py", "jarvis/coderun.py", "jarvis/codepolicy.py",
                                           "jarvis/bin/code-cli", ".github/workflows/tests.yml", "./jarvis/agent.py"]
    assert core_protected(core, [Change("jarvis/gitops.py"), Change("x.py")]) == ["jarvis/gitops.py"]
    # другой репозиторий — не ядро, даже если проект назван «jarvis»; ядро под любым id и через ссылку — ядро
    assert core_protected(tmp_path, files) == [] and core_protected("jarvis", files) == []
    (tmp_path / "core-link").symlink_to(core)
    assert core_protected(tmp_path / "core-link", files)[:1] == ["jarvis/api.py"]
    assert core_protected(tmp_path, files, core_repo=str(tmp_path.resolve()))[:1] == ["jarvis/api.py"]


def test_unsafe_file_names_block_and_are_shown_escaped():
    names = ["README.md\nВетка jarvis/x", "a\u2028b", "x\u202ey.py", "t\x7f", "n\x85m", "s\udc80.py"]
    keep, skipped = ship_filter([Change(n, "??") for n in names] + [Change("ok.py", "??")])
    assert [c.path for c in keep] == ["ok.py"]
    assert all(s["block"] and s["reason"] == "управляющие символы в имени файла" for s in skipped)
    assert [s["path"] for s in skipped] == ["README.md\\nВетка jarvis/x", "a\\u2028b", "x\\u202ey.py", "t\\x7f",
                                            "n\\x85m", "s\\udc80.py"]
    assert all(not cp.unsafe_name(s["path"]) for s in skipped)
    assert cp.shown("обычное имя.py") == "обычное имя.py"


def test_swapped_worktree_does_not_move_the_policy(tmp_path):
    """Ctx.wt — записанный при создании realpath: копию заменили ссылкой на дом — пути внутри уже «вне копии»."""
    wt = tmp_path / "run" / "wt"
    wt.mkdir(parents=True)
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    ctx = Ctx(wt=wt)
    assert path_verdict("Write", {"file_path": str(wt / "a.py")}, ctx) is None
    os.rename(wt, tmp_path / "run" / ".r")
    wt.symlink_to(home)
    for rel in (".bashrc", ".ssh/authorized_keys", ".config/systemd/user/jarvis-core.service",
                "projects/jarvis/jarvis/api.py"):
        assert path_verdict("Write", {"file_path": str(wt / rel)}, ctx), rel
        assert path_verdict("Read", {"file_path": rel}, ctx), rel
    assert not bash_verdict({"command": "cat .bashrc"}, ctx).allow
    wt.unlink()
    wt.symlink_to(tmp_path / "run" / ".r")   # и «вернуть» ссылкой нельзя: это уже не та папка
    assert path_verdict("Write", {"file_path": str(wt / "a.py")}, ctx)
