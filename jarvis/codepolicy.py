"""Правила для Claude Code в проектах: какие файлы и команды доступны агенту в рабочей копии запуска.

Настоящая граница — песочница ОС вокруг Bash (bwrap), очищенное окружение и отдельный git worktree.
Эти правила — вторая линия и подсказка модели: они отсекают очевидное и объясняют, что делать вместо.
Файловые инструменты CLI (Read/Edit/Write/Glob/Grep) песочница не покрывает, для них path_verdict — граница.

Всё, что не удалось разобрать уверенно, запрещается. Функции чистые: из ввода-вывода только Path.resolve(),
чтение package.json (package_scripts) и проверка, что программа для npx есть в node_modules/.bin.

- path_verdict — файловые инструменты;
- bash_verdict — команда Bash: свой разбор по правилам bash (кавычки, перенаправления, сегменты),
  список программ и переписывание (git --no-optional-locks, закреплённый python, npx --no-install, cargo --offline);
- ship_filter, scan_secrets, core_protected — что из изменений можно предлагать к коммиту.
"""
from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Ctx:
    wt: Path                          # рабочая копия запуска
    ro_roots: tuple[Path, ...] = ()   # цели ссылок на зависимости (.venv, node_modules) — только чтение
    python: str | None = None         # закреплённый интерпретатор, абсолютный путь
    test_cmd: str = ""
    build_cmd: str = ""
    scripts: frozenset[str] = frozenset()   # скрипты package.json рабочей копии и app/
    sensitive: bool = False


@dataclass(frozen=True)
class Verdict:
    allow: bool
    reason: str = ""
    command: str | None = None   # переписанная команда; None — выполнять как есть


@dataclass(frozen=True)
class Hit:
    file: str
    line: int    # 0 — двоичный файл
    kind: str


# Имя файла (последняя часть пути), по которому его нельзя читать и коммитить. Проверять через .search().
# .env.example и .env.sample — не секреты: читать можно, править нельзя (ENV_TEMPLATES).
SECRET_NAME = re.compile(
    r"^(?!(?-i:\.env\.example|\.env\.sample)$)\.env(?:$|\..+)"
    r"|^id_(?:rsa|ed25519|ecdsa|dsa)(?:\.pub)?$"
    r"|\.(?:pem|key|p12|pfx|keystore)$"
    r"|^\.?credentials.*\.json$"
    r"|^session\.json$"
    r"|^\.(?:netrc|npmrc|pypirc)$",
    re.IGNORECASE)
ENV_TEMPLATES = frozenset({".env.example", ".env.sample"})
FORBIDDEN_COMPONENT = frozenset({".git", ".claude", ".mcp.json"})   # и как файл, и как папка, на любом уровне

R_GIT = "коммит, ветки и push делает Jarvis после «да» владельца — просто оставь изменения в файлах"
R_INSTALL = "установка пакетов недоступна — перечисли нужные пакеты в отчёте"
R_NET = "сети нет"
R_SYS = "недоступно"
R_OTHER = "команды нет в разрешённом списке; если нужна — опиши в отчёте"
R_OUTSIDE = "путь вне рабочей копии"
R_SERVICE = "служебные файлы (.git, .claude, .mcp.json) недоступны"
R_SECRET = "файл с секретами недоступен"
R_CI = "правка CI недоступна в этой версии"

MAX_COMMAND = 4000

# ── пути ────────────────────────────────────────────────────────────────────────────────────────────


def _norm(part: str) -> str:
    """Сравнение имён без оглядки на регистр и «похожие» символы (полноширинная точка и т. п.)."""
    return unicodedata.normalize("NFKC", part).casefold()


def is_secret_name(name: str) -> bool:
    return bool(SECRET_NAME.search(name) or SECRET_NAME.search(unicodedata.normalize("NFKC", name)))


def has_forbidden(parts: Iterable[str]) -> bool:
    return any(_norm(p) in FORBIDDEN_COMPONENT for p in parts)


def unsafe_name(path: str) -> bool:
    """В имени файла управляющие символы, разрывы строк (в т. ч. U+2028/2029) или знаки направления текста:
    такое имя на карточке подтверждения могло бы нарисовать поддельные строки."""
    return any(unicodedata.category(ch)[0] == "C" or unicodedata.category(ch) in ("Zl", "Zp") for ch in path)


def shown(path: str) -> str:
    """Имя файла для карточки и ошибок: опасные символы — видимыми экранами \\n, \\u2028 и т. п."""
    if not unsafe_name(path):
        return path
    return "".join(ch.encode("unicode_escape").decode("ascii") if unicodedata.category(ch)[0] == "C"
                   or unicodedata.category(ch) in ("Zl", "Zp") else ch for ch in path)


def _raw_ok(raw: object) -> bool:
    if not isinstance(raw, str) or not raw or len(raw) > 4096:
        return False
    return not any(unicodedata.category(ch).startswith("C") for ch in raw)


def _resolve(raw: str, base: Path) -> Path | None:
    try:
        p = Path(raw)
        return (p if p.is_absolute() else base / p).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _wt(ctx: Ctx) -> Path:
    """Рабочая копия — ровно тот realpath, что ядро записало при создании; заново по ссылкам его не разрешаем.

    Иначе подменённая агентом на ссылку копия «переехала» бы вместе с проверкой (например, в домашнюю папку)."""
    return Path(os.path.abspath(ctx.wt))


def _roots(ctx: Ctx) -> tuple[Path, tuple[Path, ...]]:
    """Рабочая копия и цели зависимостей; «/», домашняя папка и прочие предки копии целями не бывают."""
    wt = _wt(ctx)
    ro = (Path(r).resolve() for r in ctx.ro_roots)
    return wt, tuple(r for r in ro if not wt.is_relative_to(r))


def _lexical_parts(raw: str, roots: Iterable[Path]) -> tuple[str, ...]:
    """Части пути как написано (до resolve): «sub/.git/..» должен попасться, хотя ведёт в sub."""
    p = Path(raw)
    if p.is_absolute():
        for root in roots:
            if p.is_relative_to(root):
                return p.relative_to(root).parts
    return p.parts


def _is_workflow(rel: tuple[str, ...]) -> bool:
    low = tuple(_norm(p) for p in rel[:2])
    return low == (".github", "workflows") or low == (".github",)


def _sensitive_data(rel: tuple[str, ...]) -> bool:
    if any(_norm(p) in ("dumps", "fixtures") for p in rel[:-1]):
        return True
    return bool(rel) and re.search(r"\.(?:db|sqlite\w*|csv|sql|parquet)$", rel[-1], re.IGNORECASE) is not None


def _target(tool: str, raw: object, ctx: Ctx) -> str | None:
    """Проверка одного пути для Read/Edit/Write (Glob и Grep проверяют свой path как Read)."""
    if not _raw_ok(raw):
        return "не указан путь или в нём недопустимые символы"
    raw = str(raw)
    if raw.startswith("~"):
        return f"{R_OUTSIDE}: {raw}"
    wt, ro = _roots(ctx)
    target = _resolve(raw, wt)
    if target is None:
        return f"путь не разобран: {raw}"
    write = tool in ("Edit", "Write")
    ro_root = next((r for r in ro if target.is_relative_to(r)), None)
    if target.is_relative_to(wt) and ro_root is None:
        rel = target.relative_to(wt).parts
    elif ro_root is not None and not write:
        rel = target.relative_to(ro_root).parts
    else:
        return f"{R_OUTSIDE}: {raw}"
    if has_forbidden((*_lexical_parts(raw, (ctx.wt, wt, *ctx.ro_roots, *ro)), *rel)):
        return R_SERVICE
    names = {Path(raw).name, target.name}
    if write and names & ENV_TEMPLATES:
        return "шаблон .env только для чтения"
    if any(is_secret_name(n) for n in names if n):
        return R_SECRET
    if write and not rel:
        return "саму рабочую копию менять нельзя"
    if write and _is_workflow(rel):
        return R_CI
    if not write and ctx.sensitive and _sensitive_data(rel):
        return "данные чувствительного проекта недоступны"
    return None


def _bad_pattern(pattern: str) -> bool:
    """Шаблон Glob/Grep должен оставаться внутри: не абсолютный, без «~», «..» и «{/…}»."""
    return (pattern.startswith("/") or Path(pattern).is_absolute() or "~" in pattern or ".." in pattern
            or re.search(r"[{,]\s*/", pattern) is not None or has_forbidden(re.split(r"[/{},]", pattern)))


def path_verdict(tool: str, inp: dict, ctx: Ctx) -> str | None:
    """Причина отказа для файлового инструмента CLI или None, если можно."""
    if not isinstance(inp, Mapping):
        return "непонятные параметры инструмента"
    if tool in ("Read", "Edit", "Write"):
        return _target(tool, inp.get("file_path"), ctx)
    if tool not in ("Glob", "Grep"):
        return "инструмент недоступен"
    pattern_key = "pattern" if tool == "Glob" else "glob"
    pattern = inp.get(pattern_key)
    if tool == "Glob" and not (_raw_ok(pattern) and str(pattern).strip()):
        return "не указан шаблон"
    if pattern is not None and (not _raw_ok(pattern) or _bad_pattern(str(pattern))):
        return "шаблон должен быть относительным, без «..» и «~»"
    kind = inp.get("type") if tool == "Grep" else None
    if kind is not None and not (isinstance(kind, str) and re.fullmatch(r"[A-Za-z0-9_+-]{1,32}", kind)):
        return "непонятный тип файлов"
    path = inp.get("path")
    return None if path is None or path == "" else _target("Read", path, ctx)


def package_scripts(wt: Path) -> frozenset[str]:
    """Имена скриптов package.json рабочей копии и app/ — читаются один раз на запуск."""
    names: set[str] = set()
    for f in (wt / "package.json", wt / "app" / "package.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        scripts = data.get("scripts") if isinstance(data, dict) else None
        if isinstance(scripts, dict):
            names |= {k for k in scripts if isinstance(k, str) and re.fullmatch(r"[\w][\w:.-]{0,63}", k)}
    return frozenset(names)


# ── разбор команды ──────────────────────────────────────────────────────────────────────────────────


class _Deny(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class _Word:
    text: str     # значение после снятия кавычек
    raw: str      # как написано
    quoted: bool


@dataclass
class _Op:
    op: str
    fd: int | None = None


@dataclass
class _Seg:
    words: list[_Word]
    redirs: list[tuple[int | None, str, str]]


RAW_DENY = (("\n", "команда должна быть в одну строку"), ("$(", "подстановка $(…) недоступна"),
            ("`", "обратные кавычки недоступны"), ("<(", "подстановка процесса недоступна"),
            (">(", "подстановка процесса недоступна"), ("${", "подстановка ${…} недоступна"),
            ("<<", "heredoc недоступен — создай файл через Write"))
GLOB = "шаблоны * ? [ ] без кавычек недоступны — используй Glob или find с -name '…'"
UNQUOTED = {"$": "переменные $… недоступны", "*": GLOB, "?": GLOB, "[": GLOB, "]": GLOB,
            "{": "фигурные скобки без кавычек недоступны", "}": "фигурные скобки без кавычек недоступны",
            "!": "! без кавычек недоступен"}
OPS = ("&>>", "<<<", "&>", ">>", ">|", ">&", "<<", "<&", "<>", "&&", "||", "|&", ";;", ";&",
       ">", "<", "|", "&", ";", "(", ")")
SEPARATORS = frozenset({";", "&&", "||", "|"})
ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")


class _Lexer:
    """Слова и операторы по правилам bash для простого подмножества; всё сложнее — отказ."""

    def __init__(self, s: str):
        self.s, self.i, self.out = s, 0, []
        self._reset()

    def _reset(self) -> None:
        self.buf: list[str] = []
        self.start, self.quoted = -1, False

    def _begin(self) -> None:
        if self.start < 0:
            self.start = self.i

    def _flush(self) -> None:
        if self.start >= 0:
            self.out.append(_Word("".join(self.buf), self.s[self.start:self.i], self.quoted))
        self._reset()

    def run(self) -> list[_Word | _Op]:
        while self.i < len(self.s):
            c = self.s[self.i]
            if c in " \t":
                self._flush()
                self.i += 1
            elif c == "'":
                self._single()
            elif c == '"':
                self._double()
            elif c == "\\":
                self._escape()
            elif c in "|&;<>()":
                self._operator()
            else:
                self._plain(c)
        self._flush()
        return self.out

    def _plain(self, c: str) -> None:
        if c in UNQUOTED:
            raise _Deny(UNQUOTED[c])
        if c == "#" and self.start < 0:
            raise _Deny("комментарии в команде недоступны")
        # ~ раскрывается в начале слова и после = или : (a=~/x) — там запрещён, внутри (HEAD~1) — обычный знак
        if c == "~" and (self.start < 0 or (self.buf and self.buf[-1][-1:] in ("=", ":"))):
            raise _Deny("~ недоступна — пиши пути внутри рабочей копии")
        self._begin()
        self.buf.append(c)
        self.i += 1

    def _single(self) -> None:
        end = self.s.find("'", self.i + 1)
        if end < 0:
            raise _Deny("незакрытая кавычка")
        self._begin()
        self.quoted = True
        self.buf.append(self.s[self.i + 1:end])
        self.i = end + 1

    def _double(self) -> None:
        self._begin()
        self.quoted = True
        s, i = self.s, self.i + 1
        while i < len(s):
            c = s[i]
            if c == '"':
                self.i = i + 1
                return
            if c == "\\" and i + 1 < len(s) and s[i + 1] in '"\\$`':
                self.buf.append(s[i + 1])
                i += 2
                continue
            if c in "$`":
                raise _Deny("подстановки в двойных кавычках недоступны — используй одинарные")
            self.buf.append(c)
            i += 1
        raise _Deny("незакрытая кавычка")

    def _escape(self) -> None:
        if self.i + 1 >= len(self.s):
            raise _Deny("\\ в конце команды")
        self._begin()
        self.quoted = True
        self.buf.append(self.s[self.i + 1])
        self.i += 2

    def _operator(self) -> None:
        op = next(o for o in OPS if self.s.startswith(o, self.i))
        digits = "".join(self.buf)
        if op[0] in "<>" and self.start >= 0 and not self.quoted and digits.isascii() and digits.isdigit():
            fd: int | None = int(digits)   # 2>&1: цифры вплотную к > — номер дескриптора, а не слово
            self._reset()
        else:
            fd = None
            self._flush()
        self.out.append(_Op(op, fd))
        self.i += len(op)


def _split(items: list[_Word | _Op]) -> tuple[list[_Seg], list[str]]:
    """Сегменты между ; && || | и их перенаправления."""
    segs, seps = [], []
    cur = _Seg([], [])
    k = 0
    while k < len(items):
        t = items[k]
        k += 1
        if isinstance(t, _Word):
            cur.words.append(t)
        elif t.op in SEPARATORS:
            segs.append(cur)
            seps.append(t.op)
            cur = _Seg([], [])
        elif t.op in (">", ">>", ">&"):
            if k >= len(items) or not isinstance(items[k], _Word):
                raise _Deny("перенаправление без файла")
            cur.redirs.append((t.fd, t.op, items[k].text))
            k += 1
        elif t.op in ("&", "|&"):
            raise _Deny("фоновый запуск и |& недоступны")
        elif t.op in ("(", ")"):
            raise _Deny("скобки (подоболочки) недоступны")
        else:
            raise _Deny(f"оператор {t.op} недоступен")
    segs.append(cur)
    if any(not seg.words for seg in segs):
        raise _Deny("пустая команда между ; && || |")
    return segs, seps


def _check_raw(cmd: str) -> None:
    for frag, reason in RAW_DENY:
        if frag in cmd:
            raise _Deny(reason)
    if cmd.rstrip().endswith("&"):
        raise _Deny("фоновый запуск & недоступен")
    for ch in cmd:
        cat = unicodedata.category(ch)
        if ch != "\t" and (cat.startswith("C") or (cat.startswith("Z") and ch != " ")):
            raise _Deny("в команде управляющие или невидимые символы")


# ── проверки путей в аргументах ─────────────────────────────────────────────────────────────────────


def _need(arg: str, cwds: list[Path], ctx: Ctx, mode: str) -> None:
    """mode: Read — внутри копии или зависимостей; Write — как Edit; Tree — внутри копии, саму копию можно."""
    wt, ro = _roots(ctx)
    for cwd in cwds:
        full = os.path.join(cwd, arg)
        reason = path_verdict("Read" if mode == "Tree" else mode, {"file_path": full}, ctx)
        if reason:
            reason = reason.replace(full, arg)   # модели — путь так, как она его написала
            raise _Deny(reason if arg in reason else f"{reason} ({arg})")
        if mode == "Tree":
            target = _resolve(full, wt)
            if target is None or not target.is_relative_to(wt) or any(target.is_relative_to(r) for r in ro):
                raise _Deny(f"{R_OUTSIDE}: {arg}")


FREE_VALUE = ("--exclude", "--exclude-dir")   # исключения только сужают чтение: «--exclude-dir=.git» можно


def _opt_in(a: str, opts: Iterable[str]) -> bool:
    name = a.split("=", 1)[0]
    return any(name == o or (len(o) == 2 and not a.startswith("--") and a.startswith(o)) for o in opts)


def _args(args: list[str], cwds: list[Path], ctx: Ctx, mode: str = "Read", *, deny: Iterable[str] = (),
          write_opts: Iterable[str] = (), cluster_deny: str = "", test_ids: bool = False) -> None:
    """Общая проверка аргументов: позиционные — пути, значения --key=value — тоже, ключи из deny — отказ."""
    deny, write_opts = tuple(deny), tuple(write_opts)
    positional = False
    k = 0
    while k < len(args):
        a = args[k]
        k += 1
        if positional or a == "-" or not a.startswith("-"):
            _need(a.split("::", 1)[0] if test_ids else a, cwds, ctx, mode)
            continue
        if a == "--":
            positional = True
            continue
        name, eq, value = a.partition("=")
        if _opt_in(a, deny) or (not a.startswith("--") and set(a[1:]) & set(cluster_deny)):
            raise _Deny(f"ключ {name} недоступен")
        if _opt_in(a, write_opts):
            if eq:
                v = value
            elif name in write_opts:
                v = args[k] if k < len(args) else ""
                k += 1
            else:
                v = a[2:]
            _need(v, cwds, ctx, "Write")
        elif eq and name not in FREE_VALUE:
            _need(value, cwds, ctx, mode)
        elif "/" in a:
            raise _Deny(f"путь внутри ключа {a} не разобран — передай путь отдельным аргументом")


# ── программы ───────────────────────────────────────────────────────────────────────────────────────

INSTALLERS = frozenset({"pip", "pip3", "uv", "uvx", "poetry", "pipx", "bun", "bunx", "apt", "apt-get", "aptitude",
                        "dpkg", "snap", "flatpak", "brew", "conda", "mamba", "micromamba", "gem", "easy_install",
                        "dnf", "yum", "pacman", "corepack"})
NETWORK = frozenset({"curl", "wget", "gh", "ssh", "scp", "sftp", "rsync", "nc", "ncat", "netcat", "socat", "telnet",
                     "ftp", "http", "https", "aria2c", "ping", "dig", "nslookup", "host"})
SYSTEM = frozenset({"sudo", "su", "doas", "pkexec", "docker", "podman", "systemctl", "systemd-run", "kill", "pkill",
                    "killall", "crontab", "at", "chmod", "chown", "chgrp", "mount", "umount", "nohup", "setsid", "eval",
                    "exec", "source", ".", "env", "xargs", "time", "nice", "ionice", "timeout", "stdbuf", "command",
                    "builtin", "trap", "ulimit", "export", "unset", "set", "alias", "declare", "sh", "bash", "zsh",
                    "dash", "ksh", "fish", "csh", "tcsh", "busybox", "perl", "ruby", "php", "lua", "script", "watch",
                    "strace", "ltrace", "gdb", "chroot", "unshare", "nsenter", "bwrap", "flock", "screen", "tmux"})

READERS = frozenset({"ls", "cat", "head", "tail", "wc", "sort", "uniq", "cut", "diff", "grep", "rg", "test"})
NO_FILES = frozenset({"pwd", "echo", "printf", "true", "false", "tr"})
WRITERS = frozenset({"mkdir", "touch", "cp", "mv", "rm"})
READER_DENY = {"sort": ("--output", "--compress-program", "--temporary-directory"),
               "rg": ("--pre", "--pre-glob", "--hostname-bin"),
               "tail": ("--follow",)}
READER_CLUSTER = {"sort": "oT", "tail": "fF"}

GIT_READ = frozenset({"status", "diff", "log", "show", "blame", "grep", "ls-files", "rev-parse", "check-ignore"})
GIT_DENY = ("-c", "-C", "--git-dir", "--work-tree", "--exec-path", "--output", "--ext-diff", "--textconv",
            "--upload-pack", "--no-index", "--contents", "--open-files-in-pager", "-O", "--orderfile",
            "--exclude-from", "-X", "--ignore-revs-file", "--exclude-per-directory", "--namespace",
            "--super-prefix", "--config-env")

FIND_DENY = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls",
                       "-L", "-follow", "-files0-from"})

SED_FLAGS = frozenset({"-n", "-E", "-r", "--quiet", "--silent", "--regexp-extended"})
_ADDR = r"(?:\d+|\$|/(?:[^/\\\n]|\\.)*/)"
SED_SCRIPT = re.compile(rf"(?:{_ADDR}(?:,{_ADDR})?)?\s*(?:[pdq=]|s/(?:[^/\\\n]|\\.)*/(?:[^/\\\n]|\\.)*/[gpiImM0-9]*)")

PY_FLAGS = frozenset({"-u", "-B", "-O", "-OO", "-q", "-E", "-s", "-I", "-P", "-b", "-bb"})
PY_MODULES = frozenset({"pytest", "unittest", "mypy", "ruff", "compileall", "py_compile"})
PY_INSTALL = frozenset({"pip", "pip3", "ensurepip", "venv", "virtualenv", "pipx", "uv", "poetry", "conda"})

PKG_INSTALL = frozenset({"i", "install", "ci", "add", "update", "up", "upgrade", "dlx", "exec", "x", "link", "ln",
                         "uninstall", "remove", "rm", "un", "unlink", "rebuild", "rb", "audit", "prune", "dedupe",
                         "ddp", "publish", "create", "init", "import", "patch", "fetch", "global", "pack", "install-test",
                         "it", "cit", "clean-install"})
NPX_INSTALL = frozenset({"-y", "--yes", "-p", "--package", "--ignore-existing"})
BIN_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]{0,63}")

CARGO_OK = frozenset({"test", "build", "check", "clippy"})
CARGO_INSTALL = frozenset({"add", "install", "update", "fetch", "vendor", "publish", "login", "search", "remove",
                           "uninstall", "generate-lockfile"})
GO_OK = frozenset({"test", "build", "vet"})
GO_INSTALL = frozenset({"get", "install", "mod", "download", "work"})
GO_DENY = frozenset({"exec", "toolexec", "vettool", "overlay", "modfile", "C", "pgo"})
GO_WRITE = ("-o", "-coverprofile", "-cpuprofile", "-memprofile", "-blockprofile", "-mutexprofile", "-trace",
            "-outputdir")
MAKE_OK = frozenset({"test", "check", "lint", "build"})
PYTEST_WRITE = ("--basetemp", "--junitxml", "--junit-xml", "--log-file", "--resultlog", "--result-log",
                "--report-log", "--debug")
PYTEST_INSIDE = ("--rootdir", "--confcutdir", "--config-file")
MYPY_WRITE = ("--cache-dir", "--junit-xml", "--html-report", "--txt-report", "--xml-report", "--linecount-report",
              "--linecoverage-report", "--lineprecision-report", "--any-exprs-report", "--cobertura-xml-report",
              "--xslt-html-report", "--xslt-txt-report")


def _category(exe: str) -> str:
    base = exe.rsplit("/", 1)[-1]
    if base == "git":
        return R_GIT
    if base in INSTALLERS:
        return R_INSTALL
    if base in NETWORK:
        return R_NET
    if base in SYSTEM:
        return R_SYS
    return R_OTHER


def _h_cd(argv: list[str], cwds: list[Path], ctx: Ctx) -> list[Path]:
    if len(argv) != 2 or argv[1].startswith("-"):
        raise _Deny("cd: укажи одну папку внутри рабочей копии")
    _need(argv[1], cwds, ctx, "Tree")
    return [p for cwd in cwds if (p := _resolve(argv[1], cwd)) is not None]


def _h_read(argv: list[str], cwds: list[Path], ctx: Ctx) -> None:
    name, args = argv[0], argv[1:]
    if name == "uniq" and sum(1 for a in args if not a.startswith("-")) > 1:
        raise _Deny("uniq: вывод в файл — через > файл")
    _args(args, cwds, ctx, deny=READER_DENY.get(name, ()), cluster_deny=READER_CLUSTER.get(name, ""))


def _h_write(argv: list[str], cwds: list[Path], ctx: Ctx) -> None:
    name, args = argv[0], argv[1:]
    positional = [i for i, a in enumerate(args) if not a.startswith("-")]
    if name in ("cp", "mv") and len(positional) >= 2 and _is_wt(args[positional[-1]], cwds, ctx):
        args = args[:positional[-1]] + args[positional[-1] + 1:]   # «mv x .» — в корень копии можно
    _args(args, cwds, ctx, "Write")


def _is_wt(arg: str, cwds: list[Path], ctx: Ctx) -> bool:
    wt = _wt(ctx)
    return not has_forbidden(Path(arg).parts) and all(_resolve(arg, cwd) == wt for cwd in cwds)


def _h_find(argv: list[str], cwds: list[Path], ctx: Ctx) -> None:
    args = argv[1:]
    for a in args:
        if a in FIND_DENY or a.startswith(("-D", "-O")):
            raise _Deny(f"find: {a} недоступен — только поиск и вывод")
    starts = []
    for a in args:
        if a in ("-H", "-P"):
            continue
        if a.startswith(("-", "(", ")", "!", ",")):
            break
        starts.append(a)
    for s in starts or ["."]:
        _need(s, cwds, ctx, "Read")


def _h_sed(argv: list[str], cwds: list[Path], ctx: Ctx) -> None:
    scripts: list[str] = []
    files: list[str] = []
    args, k = argv[1:], 0
    while k < len(args):
        a = args[k]
        k += 1
        if a in SED_FLAGS:
            continue
        if a == "-e":
            if k >= len(args):
                raise _Deny("sed: -e без скрипта")
            scripts.append(args[k])
            k += 1
        elif a.startswith("-") and a != "-":
            raise _Deny(f"sed: ключ {a} недоступен — правь файлы через Edit")
        elif not scripts and not files and "-e" not in args:
            scripts.append(a)
        else:
            files.append(a)
    if not scripts or not all(SED_SCRIPT.fullmatch(s.strip()) for s in scripts):
        raise _Deny("sed: только печать строк (-n '10,20p') и простая замена s/…/…/g на вывод")
    for f in files:
        _need(f, cwds, ctx, "Read")


def _h_git(argv: list[str], cwds: list[Path], ctx: Ctx) -> list[str]:
    if len(argv) < 2:
        raise _Deny(R_GIT)
    sub, args = argv[1], argv[2:]
    if sub == "branch":
        listing = args[:1] == ["--list"] and not any(a.startswith("-") for a in args[1:])
        if args != ["--show-current"] and not listing:
            raise _Deny(R_GIT)
    elif sub not in GIT_READ:
        raise _Deny(R_GIT)
    for a in args:
        if a.startswith(GIT_DENY) or (sub == "grep" and a.startswith("-f") and not a.startswith("--")):
            raise _Deny(f"git: ключ {a.split('=', 1)[0]} недоступен")
    return ["git", "--no-optional-locks", *argv[1:]]


def _is_python(exe: str, cwds: list[Path], ctx: Ctx) -> bool:
    if exe in ("python", "python3") or (ctx.python and exe == ctx.python):
        return True
    if not ctx.python or "/" not in exe:
        return False
    pinned = Path(ctx.python).resolve()
    return all(_resolve(exe, cwd) == pinned for cwd in cwds)   # .venv/bin/python — тот же закреплённый


def _pytest_args(args: list[str], cwds: list[Path], ctx: Ctx) -> None:
    rest: list[str] = []
    k = 0
    while k < len(args):
        a = args[k]
        k += 1
        if a == "--":
            rest += args[k - 1:]
            break
        name, eq, value = a.partition("=")
        short = a.startswith("-") and not a.startswith("--")
        if short and a.startswith(("-p", "-c")) and len(a) > 2:
            name, value, eq = a[:2], a[2:], "="
        if name in ("-p", "-c", *PYTEST_INSIDE, *PYTEST_WRITE) and not eq:
            value, k = (args[k] if k < len(args) else ""), k + 1
        if name == "-p":
            if not value.startswith("no:"):
                raise _Deny("pytest -p (плагины) недоступен")
        elif name in ("-c", *PYTEST_INSIDE):
            _need(value, cwds, ctx, "Tree")
        elif name in PYTEST_WRITE:
            _need(value, cwds, ctx, "Write")
        elif name in ("-o", "--override-ini", "--pdbcls") or (short and a.startswith("-o")):
            raise _Deny(f"pytest {name} недоступен")
        elif short and len(a) > 2 and set(a[1:]) & set("pco"):
            raise _Deny(f"pytest: слитные ключи {a} с -p/-c/-o недоступны — пиши их отдельно")
        else:
            rest.append(a)
    _args(rest, cwds, ctx, test_ids=True)


def _ruff_args(args: list[str], cwds: list[Path], ctx: Ctx) -> None:
    if not args or args[0] not in ("check", "format"):
        raise _Deny("ruff: только check и format")
    _args(args[1:], cwds, ctx, "Tree", write_opts=("--cache-dir",))


MODULE_ARGS = {
    "pytest": _pytest_args,
    "ruff": _ruff_args,
    "mypy": lambda a, c, x: _args(a, c, x, deny=("--install-types", "--python-executable"), write_opts=MYPY_WRITE),
    "unittest": lambda a, c, x: _args(a, c, x),
    "compileall": lambda a, c, x: _args(a, c, x, "Tree"),
    "py_compile": lambda a, c, x: _args(a, c, x, "Tree"),
}


def _module(mod: str, args: list[str], cwds: list[Path], ctx: Ctx) -> None:
    if mod in PY_INSTALL:
        raise _Deny(R_INSTALL)
    if mod not in PY_MODULES:
        raise _Deny(f"python -m {mod} недоступен; можно: {', '.join(sorted(PY_MODULES))}")
    MODULE_ARGS[mod](args, cwds, ctx)


def _h_python(argv: list[str], cwds: list[Path], ctx: Ctx) -> list[str] | None:
    k = 1
    while k < len(argv) and argv[k] in PY_FLAGS:
        k += 1
    if k >= len(argv):
        raise _Deny("python без скрипта недоступен")
    a = argv[k]
    if a.startswith("-c"):
        raise _Deny(f"python -c: {R_SYS} — запиши код в файл внутри рабочей копии")
    if a == "-m" or (a.startswith("-m") and len(a) > 2):
        if a == "-m" and k + 1 >= len(argv):
            raise _Deny("python -m без модуля")
        mod, rest = (argv[k + 1], argv[k + 2:]) if a == "-m" else (a[2:], argv[k + 1:])
        _module(mod, rest, cwds, ctx)
    elif a.startswith("-"):
        raise _Deny(f"python: ключ {a} недоступен")
    else:
        _need(a, cwds, ctx, "Tree")
    exe = ctx.python or argv[0]
    return None if exe == argv[0] else [exe, *argv[1:]]


def _h_pytool(argv: list[str], cwds: list[Path], ctx: Ctx) -> list[str] | None:
    MODULE_ARGS[argv[0]](argv[1:], cwds, ctx)
    return [ctx.python, "-m", *argv] if ctx.python else None


def _h_pkg(argv: list[str], cwds: list[Path], ctx: Ctx) -> None:
    args = argv[1:]
    if not args:
        raise _Deny(R_INSTALL if argv[0] in ("yarn", "pnpm") else R_OTHER)   # yarn без аргументов ставит пакеты
    sub = args[0]
    if sub in PKG_INSTALL:
        raise _Deny(R_INSTALL)
    if sub == "test":
        extra = args[1:]
    elif sub == "run" and len(args) >= 2 and args[1] in ctx.scripts:
        extra = args[2:]
    elif sub == "run":
        raise _Deny(f"{argv[0]} run: такого скрипта нет в package.json")
    else:
        raise _Deny(f"{argv[0]}: только test и run <скрипт>")
    if extra and extra[0] != "--":
        raise _Deny(f"{argv[0]}: аргументы для скрипта — после --")
    _args(extra, cwds, ctx)


def _has_bin(name: str, ctx: Ctx) -> bool:
    wt, ro = _roots(ctx)
    for base in (wt, wt / "app"):
        f = base / "node_modules" / ".bin" / name
        target = _resolve(str(f), wt)
        if f.exists() and target is not None and any(target.is_relative_to(r) for r in (wt, *ro)):
            return True
    return False


def _h_npx(argv: list[str], cwds: list[Path], ctx: Ctx) -> list[str] | None:
    pinned = argv[1:2] == ["--no-install"]
    k = 2 if pinned else 1
    if k >= len(argv):
        raise _Deny(R_OTHER)
    b = argv[k]
    if b in NPX_INSTALL or b.startswith("--package="):
        raise _Deny(R_INSTALL)
    if b.startswith("-"):
        raise _Deny(f"npx: ключ {b} недоступен")
    if not BIN_NAME.fullmatch(b) or not _has_bin(b, ctx):
        raise _Deny(f"npx {b}: нет в node_modules/.bin; {R_INSTALL}")
    _args(argv[k + 1:], cwds, ctx)
    return None if pinned else ["npx", "--no-install", *argv[1:]]


def _h_node(argv: list[str], cwds: list[Path], ctx: Ctx) -> None:
    if len(argv) < 2 or argv[1].startswith("-"):
        raise _Deny("node: только скрипт внутри рабочей копии, без ключей")
    _need(argv[1], cwds, ctx, "Tree")


def _h_cargo(argv: list[str], cwds: list[Path], ctx: Ctx) -> list[str] | None:
    sub = argv[1] if len(argv) > 1 else ""
    if sub in CARGO_INSTALL:
        raise _Deny(R_INSTALL)
    if sub not in CARGO_OK:
        raise _Deny("cargo: только test, build, check, clippy")
    rest = argv[2:]
    head = rest[:rest.index("--")] if "--" in rest else rest
    _args(head, cwds, ctx, deny=("--config", "-Z"), write_opts=("--target-dir",))
    return None if "--offline" in head else ["cargo", sub, "--offline", *rest]


def _h_go(argv: list[str], cwds: list[Path], ctx: Ctx) -> None:
    sub = argv[1] if len(argv) > 1 else ""
    if sub in GO_INSTALL:
        raise _Deny(R_INSTALL)
    if sub not in GO_OK:
        raise _Deny("go: только test, build, vet")
    for a in argv[2:]:
        if a.startswith("-") and a.split("=", 1)[0].lstrip("-") in GO_DENY:
            raise _Deny(f"go: ключ {a.split('=', 1)[0]} недоступен")
    _args(argv[2:], cwds, ctx, write_opts=GO_WRITE)


def _h_make(argv: list[str], cwds: list[Path], ctx: Ctx) -> None:
    if len(argv) < 2 or any(t not in MAKE_OK for t in argv[1:]):
        raise _Deny("make: только цели test, check, lint, build, без ключей")


def _h_none(argv: list[str], cwds: list[Path], ctx: Ctx) -> None:
    return None


HANDLERS = {"git": _h_git, "find": _h_find, "sed": _h_sed, "npm": _h_pkg, "pnpm": _h_pkg, "yarn": _h_pkg,
            "npx": _h_npx, "node": _h_node, "cargo": _h_cargo, "go": _h_go, "make": _h_make,
            "pytest": _h_pytool, "mypy": _h_pytool, "ruff": _h_pytool,
            **dict.fromkeys(READERS, _h_read), **dict.fromkeys(WRITERS, _h_write),
            **dict.fromkeys(NO_FILES, _h_none)}


def _segment(argv: list[str], cwds: list[Path], ctx: Ctx) -> list[str] | None:
    """Проверка одного сегмента; возвращает переписанный argv или None."""
    if _is_python(argv[0], cwds, ctx):
        return _h_python(argv, cwds, ctx)
    handler = HANDLERS.get(argv[0])
    if handler is None:
        raise _Deny(_category(argv[0]))
    return handler(argv, cwds, ctx)


def _redirect(fd: int | None, op: str, target: str, cwds: list[Path], ctx: Ctx) -> None:
    if fd not in (None, 1, 2):
        raise _Deny("перенаправление других дескрипторов недоступно")
    if op == ">&":
        if target not in ("1", "2"):
            raise _Deny("перенаправление >& только в 1 или 2")
    elif target != "/dev/null":
        _need(target, cwds, ctx, "Write")


def _render(argv: list[str], redirs: list[tuple[int | None, str, str]]) -> str:
    parts = [shlex.quote(a) for a in argv]
    parts += [f"{'' if fd is None else fd}{op}{shlex.quote(t)}" for fd, op, t in redirs]
    return " ".join(parts)


def _bash(inp: Mapping, ctx: Ctx) -> Verdict:
    if inp.get("run_in_background"):
        raise _Deny("фоновые команды недоступны")
    if inp.get("dangerouslyDisableSandbox"):
        raise _Deny("команды вне песочницы недоступны")
    cmd = inp.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        raise _Deny("пустая команда")
    pinned = {c.strip() for c in (ctx.test_cmd, ctx.build_cmd) if c and c.strip()}
    if cmd.strip() in pinned:
        return Verdict(True)   # закреплено владельцем
    if len(cmd) > MAX_COMMAND:
        raise _Deny("слишком длинная команда")
    _check_raw(cmd)
    segs, seps = _split(_Lexer(cmd).run())
    cwds = [_wt(ctx)]
    rendered, changed = [], False
    for seg in segs:
        if ASSIGN.match(seg.words[0].raw):
            raise _Deny("присваивание переменных перед командой недоступно")
        argv = [w.text for w in seg.words]
        for fd, op, target in seg.redirs:
            _redirect(fd, op, target, cwds, ctx)
        new = None
        if argv[0] == "cd":
            cwds = cwds + _h_cd(argv, cwds, ctx)   # cd может не сработать — проверяем и старую, и новую папку
        else:
            new = _segment(argv, cwds, ctx)
        changed = changed or new is not None
        rendered.append(_render(new or argv, seg.redirs))
    if not changed:
        return Verdict(True)
    out = rendered[0]
    for sep, part in zip(seps, rendered[1:]):
        out += f" {sep} {part}"
    return Verdict(True, "", out)


def bash_verdict(inp: dict, ctx: Ctx) -> Verdict:
    """Решение по команде Bash. Неразобранное — отказ."""
    try:
        if not isinstance(inp, Mapping):
            raise _Deny("непонятные параметры команды")
        return _bash(inp, ctx)
    except _Deny as e:
        return Verdict(False, e.reason)
    except Exception:   # ошибка разбора — закрыто
        return Verdict(False, "команда не разобрана")


def updated_input(inp: dict, command: str) -> dict:
    """Вход Bash с переписанной командой: все исходные ключи сохраняются, тайм-аут не больше 15 минут."""
    try:
        timeout = int(inp.get("timeout") or 300000)
    except (TypeError, ValueError):
        timeout = 300000
    if timeout <= 0:
        timeout = 300000
    return {**inp, "command": command, "timeout": min(timeout, 900000)}


# ── что можно предлагать к коммиту ──────────────────────────────────────────────────────────────────

GENERATED = frozenset({"venv", ".venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"})
HEAVY = (".wav", ".mp3", ".mp4", ".pt", ".pth", ".onnx", ".safetensors", ".ckpt", ".bin")
MB = 1024 * 1024


def _field(item: object, name: str):
    return item.get(name) if isinstance(item, Mapping) else getattr(item, name, None)


def _new_at_base(status: object) -> bool:
    """Файла не было в базовом коммите: «??» (неотслеживаемый) или «A» (добавлен)."""
    s = str(status or "").strip()
    return "?" in s or s.startswith("A") or s.lower() in ("untracked", "added", "new")


def _skip_reason(change: object, deps_links: Iterable[str]) -> tuple[str, bool] | None:
    path = str(_field(change, "path") or "")
    parts = Path(path).parts
    name = parts[-1] if parts else ""
    if not path or has_forbidden(parts):
        return "служебный файл (.git, .claude, .mcp.json)", True
    if unsafe_name(path):
        return "управляющие символы в имени файла", True
    if is_secret_name(name):
        return "файл с секретами", True
    links = [link.strip("/") for link in deps_links if link and link.strip("/")]
    if any(path == link or path.startswith(link + "/") for link in links):
        return "ссылка на зависимости", False
    if _new_at_base(_field(change, "status")) and any(_norm(p) in GENERATED for p in parts[:-1]):
        return "окружение или результат сборки", False
    size = int(_field(change, "size") or 0)
    if size > 5 * MB:
        return "файл больше 5 МБ", False
    if name.lower().endswith(HEAVY) and size > MB:
        return "медиафайл или модель больше 1 МБ", False
    return None


def ship_filter(changes: Iterable, deps_links: Iterable[str] = ()) -> tuple[list, list[dict]]:
    """Делит изменения на те, что идут в коммит, и пропущенные: {path, reason, block}.

    block=True — секретный или служебный файл либо имя с управляющими символами: такой запуск нельзя
    отправлять вовсе. path у пропущенных — уже для показа (shown).
    """
    deps_links = tuple(deps_links)
    keep, skipped = [], []
    for change in changes:
        why = _skip_reason(change, deps_links)
        if why is None:
            keep.append(change)
        else:
            skipped.append({"path": shown(str(_field(change, "path") or "")), "reason": why[0], "block": why[1]})
    return keep, skipped


SECRET_PATTERNS = tuple((kind, re.compile(rx)) for kind, rx in (
    ("anthropic", rb"sk-ant-[A-Za-z0-9_-]{8,}"),
    ("github", rb"gh[pousr]_[A-Za-z0-9]{20,}"),
    ("github", rb"github_pat_[A-Za-z0-9_]{8,}"),
    ("aws", rb"AKIA[0-9A-Z]{16}"),
    ("private_key", rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("slack", rb"xox[bpa]-[A-Za-z0-9-]{8,}"),
    ("telegram", rb"\d{8,10}:[A-Za-z0-9_-]{35}"),
    ("assignment", rb"(?i)(?:api[_-]?key|token|secret|password)['\"]?\s*[:=]\s*['\"][^'\"\n]{12,}['\"]"),
))
KEY_MAGIC = (b"openssh-key-v1\x00", b"PuTTY-User-Key-File-")


def scan_secrets(files: dict[str, bytes], known: list[str]) -> list[Hit]:
    """Секреты в полном содержимом файлов: образцы ключей, известные значения (от 12 знаков), ключи SSH."""
    needles = {k.strip().encode() for k in known if isinstance(k, str) and len(k.strip()) >= 12}
    hits: list[Hit] = []
    seen: set[tuple[str, int, str]] = set()
    for name, data in files.items():
        if isinstance(data, str):
            data = data.encode()
        binary = b"\0" in data[:8192]
        found = [(kind, m.start()) for kind, rx in SECRET_PATTERNS for m in rx.finditer(data)]
        found += [("known", pos) for n in needles for pos in _positions(data, n)]
        found += [("key_file", pos) for magic in KEY_MAGIC for pos in _positions(data, magic)]
        for kind, pos in found:
            hit = Hit(name, 0 if binary else data.count(b"\n", 0, pos) + 1, kind)
            if (hit.file, hit.line, hit.kind) not in seen:
                seen.add((hit.file, hit.line, hit.kind))
                hits.append(hit)
    return hits


def _positions(data: bytes, needle: bytes) -> list[int]:
    out, pos = [], data.find(needle)
    while pos >= 0:
        out.append(pos)
        pos = data.find(needle, pos + 1)
    return out


CORE_FILES = frozenset(f"jarvis/{n}.py" for n in ("api", "confirm", "agent", "access", "overrides", "config",
                                                  "codepolicy", "coderun", "gitops"))


# Репозиторий, из которого работает само ядро: правки в нём — правки ядра, как бы проект ни назывался.
CORE_REPO = os.path.realpath(Path(__file__).resolve().parent.parent)


def core_protected(repo: str | os.PathLike, files: Iterable, core_repo: str | None = None) -> list[str]:
    """Файлы ядра Jarvis среди изменений: такой запуск подтверждается только в приложении.

    Решает путь репозитория (realpath), а не имя проекта: id при закреплении можно выбрать любой."""
    if not repo or os.path.realpath(repo) != (core_repo or CORE_REPO):
        return []
    out = []
    for f in files:
        path = str(f if isinstance(f, str) else _field(f, "path") or "")
        norm = posixpath.normpath(path) if path else ""
        if norm in CORE_FILES or norm.startswith(("jarvis/bin/", ".github/workflows/")):
            out.append(path)
    return out
