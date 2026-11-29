"""Все вызовы git и gh, которые делает само ядро для запусков Claude Code в репозиториях проектов.

Агент правит файлы только в отдельной копии (git worktree) и не умеет ни коммитить, ни отправлять. Коммит,
push и черновик PR делает этот модуль — фиксированными командами, без shell, и только после «да» владельца.

Чем защищены вызовы:
- каждый git идёт с HARD: без хуков, без fsmonitor, без внешних diff-программ, без протокола ext;
- для копии git-каталог и рабочая папка задаются явно (G). Файл <wt>/.git агент может переписать, поэтому
  перед каждым вызовом verify_worktree сверяет его с тем, что записали мы, — иначе GitTamper;
- окружение без ключей ядра из .env и без GITHUB_TOKEN: push и gh идут от входа `gh auth` владельца;
- push только ветки jarvis/… в закреплённый origin, никогда в основную ветку и никогда --force.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values

try:
    from .codepolicy import SECRET_NAME
except ImportError:  # модуль политики ещё не на месте — тот же шаблон, что в спецификации
    SECRET_NAME = re.compile(
        r"^\.env($|\..+)|^id_(rsa|ed25519|ecdsa|dsa)(\.pub)?$|\.(pem|key|p12|pfx|keystore)$"
        r"|^\.?credentials.*\.json$|^session\.json$|^\.netrc$|^\.npmrc$|^\.pypirc$")
try:
    from .codepolicy import FORBIDDEN_COMPONENT
except ImportError:
    FORBIDDEN_COMPONENT = frozenset({".git", ".claude", ".mcp.json"})

ENV_FILE = Path(".env")   # ключи ядра: их имена убираются из окружения git и gh
READABLE = frozenset({".env.example", ".env.sample"})  # образцы настроек секретом не считаются
CO_AUTHOR = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
DIFF_LIMIT = 2_000_000
GIT_TIMEOUT = 120.0
FETCH_TIMEOUT = 60.0
JAIL_TIMEOUT = 600.0      # проверка тестами — 10 минут
OUTPUT_TAIL = 65536       # сколько последнего вывода проверки держим в памяти
JAIL_MARK = "jarvis-jail-started"   # первая строка вывода песочницы проверки, её печатает ядро до команды
PUSHERS = frozenset({"WRITE", "MAINTAIN", "ADMIN"})
# Переменные, которыми можно увести git в чужой репозиторий или подсунуть ему настройки.
GIT_REDIRECT = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_EXEC_PATH",
                "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES")
TOKENS = ("GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
NAME = re.compile(r"[a-z0-9_-]{1,40}")
RUN_ID = re.compile(r"[A-Za-z0-9_-]{4,64}")
BRANCH = re.compile(r"jarvis/[A-Za-z0-9._-]+")
SLUG = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class GitError(Exception):
    """Команда git или gh не удалась; текст — по-русски, для карточки запуска."""


class PushRefused(GitError):
    """Ядро отказалось отправлять: не тот origin, основная ветка, не jarvis/…"""


class DiffTooLarge(GitError):
    """Diff больше предела: его открывают локально, а не в приложении."""


class GitTamper(Exception):
    """Файл <wt>/.git или сама копия подменены. Не GitError, чтобы общий обработчик сбоев его не проглотил:
    запуск блокируется."""


class JailNotStarted(Exception):
    """Песочница проверки не запустилась (bwrap упал до команды). Решает метка ядра в начале вывода, а не текст
    команды: тесты агента не могут выдать свой провал за «не запускались»."""

    def __init__(self, output: str):
        super().__init__(output.strip()[-300:] or "bwrap не запустился")
        self.output = output


@dataclass(frozen=True)
class Change:
    path: str
    status: str        # "A" — новый, "M" — изменён, "D" — удалён
    added: int
    removed: int
    binary: bool
    size: int          # байт в копии сейчас; у удалённого 0


# ── окружение и общие части команд ──────────────────────────────────────────

def core_env() -> dict[str, str]:
    """Окружение ядра без его ключей: ни .env, ни ключи из приложения, ни токены GitHub не доходят до git и gh."""
    from .overrides import FIELDS
    drop = set(dotenv_values(ENV_FILE)) | {f.key for f in FIELDS} | set(TOKENS) | set(GIT_REDIRECT)
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", LC_ALL="C",
               GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    return env


def hard(run_dir: Path | None = None) -> list[str]:
    """Настройки поверх любого конфига репозитория. excludesFile — только у копии: там список ссылок на зависимости."""
    out = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "diff.external=",
           "-c", "protocol.ext.allow=never", "-c", "protocol.file.allow=user"]
    if run_dir is not None:
        out += ["-c", f"core.excludesFile={run_dir}/exclude"]
    return out


HARD = hard()


def G(repo: Path, wt: Path, gitdir: Path) -> list[str]:
    """git для копии: каталог и рабочая папка — явно, из файла <wt>/.git ничего не берётся."""
    return ["git", "--literal-pathspecs", *hard(Path(wt).parent), f"--git-dir={gitdir}", f"--work-tree={wt}"]


def M(repo: Path) -> list[str]:
    """git для основного репозитория владельца."""
    return ["git", "-C", str(repo), *HARD]


async def _exec(argv: list[str], *, cwd: Path | None = None, timeout: float = GIT_TIMEOUT,
                stdout=asyncio.subprocess.PIPE) -> tuple[int, bytes, bytes]:
    """Запустить без shell, с чистым окружением; по тайм-ауту убить всю группу процессов."""
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=core_env(), stdin=asyncio.subprocess.DEVNULL, stdout=stdout,
        stderr=asyncio.subprocess.PIPE, start_new_session=True)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        _killpg(proc.pid)
        await proc.wait()
        raise
    return proc.returncode, out or b"", err or b""


async def _git(argv: list[str], what: str, **kw) -> bytes:
    """Выполнить и вернуть stdout; ненулевой код — GitError с концом stderr."""
    try:
        code, out, err = await _exec(argv, **kw)
    except TimeoutError:
        raise GitError(f"{what}: git не ответил вовремя") from None
    if code != 0:
        raise GitError(f"{what}: {err.decode(errors='replace').strip()[-300:] or f'код {code}'}")
    return out


def _killpg(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _z(out: bytes) -> list[str]:
    return [x for x in out.decode(errors="surrogateescape").split("\0") if x]


def _get(pin, key: str, default=None):
    """Закреплённые настройки проекта: строка из базы (dict) или объект с полями."""
    return pin.get(key, default) if isinstance(pin, Mapping) else getattr(pin, key, default)


def is_secret(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name not in READABLE and bool(SECRET_NAME.search(name))


def is_forbidden(path: str) -> bool:
    parts = [p for p in path.split("/") if p]
    if hasattr(FORBIDDEN_COMPONENT, "search"):
        return any(FORBIDDEN_COMPONENT.search(p) for p in parts)
    return any(p in FORBIDDEN_COMPONENT for p in parts)


# ── копия (worktree) ────────────────────────────────────────────────────────

def wt_intact(wt: Path | str) -> bool:
    """Копия на месте: не ссылка, и её realpath — тот самый путь, что ядро записало при создании."""
    return bool(str(wt)) and not os.path.islink(wt) and os.path.realpath(wt) == os.path.abspath(wt)


def verify_worktree(wt: Path, gitdir: Path) -> None:
    """Копия — та самая папка, что создало ядро, а <wt>/.git — обычный файл ровно с тем содержимым, что записал
    git при создании. Иначе GitTamper.

    wt — realpath, записанный при создании: если копию заменили ссылкой (или переименовали и подложили ссылку
    обратно), её realpath уже другой."""
    if not wt_intact(wt):
        raise GitTamper(f"копия {wt} подменена ссылкой — запуск остановлен")
    marker = Path(wt) / ".git"
    try:
        ok = not marker.is_symlink() and marker.is_file() and marker.read_bytes() == f"gitdir: {gitdir}\n".encode()
    except OSError:
        ok = False
    if not ok:
        raise GitTamper(f"файл {marker} подменён — запуск остановлен")


async def head(repo: Path, wt: Path, gitdir: Path) -> str:
    """Коммит, на котором сейчас стоит копия."""
    verify_worktree(wt, gitdir)
    return (await _git([*G(repo, wt, gitdir), "rev-parse", "HEAD"], "коммит копии")).decode().strip()


async def default_branch(repo: Path) -> str:
    """Основная ветка: куда смотрит origin/HEAD, а без него — текущая ветка основной копии."""
    try:
        ref = (await _git([*M(repo), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], "основная ветка")).decode()
        return ref.strip().removeprefix("origin/")
    except GitError:
        out = await _git([*M(repo), "symbolic-ref", "--short", "HEAD"], "основная ветка")
        return out.decode().strip()


async def fetch(repo: Path, branch: str) -> bool:
    """Свежая основная ветка из origin. False — сети нет или origin недоступен: работаем от локальной."""
    if not branch or branch.startswith("-") or ".." in branch:
        return False
    try:
        await _git([*M(repo), "fetch", "--no-tags", "--no-recurse-submodules", "origin",
                    f"refs/heads/{branch}:refs/remotes/origin/{branch}"], "fetch", timeout=FETCH_TIMEOUT)
    except GitError:
        return False
    return True


async def _common_dir(repo: Path) -> Path:
    out = await _git([*M(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"], "каталог git")
    return Path(out.decode().strip())


async def create_worktree(repo: Path, run_id: str, base_ref: str, run_dir: Path, *, project: str | None = None,
                          deps_links: Iterable[str] = (), day: str | None = None) -> tuple[Path, Path, str, str]:
    """Отдельная копия <run_dir>/wt на новой ветке jarvis/<проект>-<дата>-<id4>. Основная копия не трогается."""
    repo, run_dir = Path(repo), Path(run_dir)
    project = project or repo.name.lower()
    if not NAME.fullmatch(project) or not RUN_ID.fullmatch(run_id):
        raise GitError("недопустимое имя проекта или запуска")
    branch = f"jarvis/{project}-{day or datetime.now().strftime('%Y%m%d')}-{run_id[:4]}"
    base_sha = (await _git([*M(repo), "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}"],
                           "база")).decode().strip()
    run_dir.mkdir(parents=True, exist_ok=True)
    links = _deps(deps_links)
    (run_dir / "exclude").write_text("".join(f"/{rel}\n" for rel in links), encoding="utf-8")
    wt = Path(os.path.realpath(run_dir / "wt"))   # дальше везде — этот путь, заново по ссылкам не разрешаем
    await _git([*M(repo), "worktree", "add", "--no-track", "-b", branch, str(wt), base_sha], "создание копии")
    try:
        gitdir = _gitdir_of(wt, await _common_dir(repo))
        await _git([*M(repo), "worktree", "lock", "--reason", "jarvis-run", str(wt)], "закрепление копии")
        for rel in links:
            _link(repo, wt, rel)
    except BaseException:
        # сбой или отмена после «worktree add»: ни ветки jarvis/…, ни записи о копии оставаться не должно
        with contextlib.suppress(Exception):
            await asyncio.shield(discard(repo, wt, None, branch, pushed=False))
        raise
    return wt, gitdir, branch, base_sha


def _gitdir_of(wt: Path, common: Path) -> Path:
    """Где git завёл служебный каталог копии. Читается сразу после создания, пока агента ещё нет."""
    text = (wt / ".git").read_text(encoding="utf-8")
    gitdir = Path(text.removeprefix("gitdir: ").strip())
    if not text.startswith("gitdir: ") or gitdir.parent.resolve() != (common / "worktrees").resolve():
        raise GitTamper(f"неожиданный файл {wt}/.git после создания копии")
    return gitdir


def _deps(rels: Iterable[str]) -> list[str]:
    """Пути ссылок на зависимости: только относительные, без «..» и запретных имён."""
    out = []
    for rel in rels:
        rel = str(rel).strip().strip("/")
        if not rel or rel.startswith("~") or ".." in rel.split("/") or is_forbidden(rel) or "\n" in rel:
            raise GitError(f"недопустимая ссылка на зависимости: {rel!r}")
        out.append(rel)
    return out


def _link(repo: Path, wt: Path, rel: str) -> None:
    """<wt>/<rel> → <repo>/<rel>, если у владельца это есть и в копии место свободно (не отслеживается git)."""
    target, at = repo / rel, wt / rel
    if not target.exists() or at.exists() or at.is_symlink():
        return
    at.parent.mkdir(parents=True, exist_ok=True)
    at.symlink_to(target)


async def tracked_secrets(repo: Path, base_sha: str) -> list[str]:
    """Секреты в самом коммите базы (не в индексе владельца): такой проект без разрешения не запускается."""
    out = await _git([*M(repo), "ls-tree", "-r", "-z", "--name-only", "--end-of-options", base_sha], "состав базы")
    return [p for p in _z(out) if is_secret(p)]


async def main_index_warnings(repo: Path) -> list[str]:
    """Секретные файлы, проиндексированные в основной копии. Только предупреждение: в запуск они не попадают."""
    out = await _git(["git", "--no-optional-locks", "-C", str(repo), *HARD, "diff", "--cached", "--name-only",
                      "-z", "--no-ext-diff", "--no-textconv"], "индекс")
    return [p for p in _z(out) if is_secret(p)]


# ── изменения и diff ────────────────────────────────────────────────────────

async def _untracked(repo: Path, wt: Path, gitdir: Path) -> list[str]:
    out = await _git([*G(repo, wt, gitdir), "status", "--porcelain=v1", "-z", "--untracked-files=all",
                      "--ignore-submodules"], "состояние копии")
    # «каталог/» — вложенный репозиторий: такое не показываем и не коммитим
    return [e[3:] for e in _z(out) if e.startswith("?? ") and not e.endswith("/")]


async def hidden(repo: Path, wt: Path, gitdir: Path, deps_links: Iterable[str] = ()) -> list[str]:
    """Новые файлы, которых не видно в changes(): скрытые .gitignore (в т. ч. подложенным агентом) и вложенные
    репозитории. В коммит они не попадут, но тесты в песочнице ядра их бы выполнили. Ссылки на зависимости — не в счёт."""
    verify_worktree(wt, gitdir)
    g = G(repo, wt, gitdir)
    out = _z(await _git([*g, "ls-files", "-z", "--others", "--ignored", "--exclude-standard"],
                        "скрытые файлы копии"))
    status = _z(await _git([*g, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules"],
                           "состояние копии"))
    out += [e[3:] for e in status if e.startswith("?? ") and e.endswith("/")]
    links = {rel.strip("/") for rel in deps_links if str(rel).strip("/")}
    return sorted({p for p in out if p.rstrip("/") not in links})


async def _tracked(repo: Path, wt: Path, gitdir: Path, base_sha: str) -> dict[str, list]:
    """{путь: [статус, +, −, двоичный]} для отслеживаемых файлов относительно базы."""
    g, opts = G(repo, wt, gitdir), ["--no-ext-diff", "--no-textconv", "--no-renames", "-z"]
    names = _z(await _git([*g, "diff", "--name-status", *opts, base_sha, "--"], "список изменений"))
    out = {path: [status[0], 0, 0, False] for status, path in zip(names[::2], names[1::2])}
    nums = _z(await _git([*g, "diff", "--numstat", *opts, base_sha, "--"], "счёт строк"))
    for entry in nums:
        added, removed, path = entry.split("\t", 2)
        if path in out:
            binary = added == "-"
            out[path][1:] = [0 if binary else int(added), 0 if binary else int(removed), binary]
    return out


async def changes(repo: Path, wt: Path, gitdir: Path, base_sha: str) -> list[Change]:
    """Что поменялось в копии относительно базы, включая новые неотслеживаемые файлы."""
    verify_worktree(wt, gitdir)
    result = [Change(p, s, a, r, b, _size(wt / p)) for p, (s, a, r, b) in
              (await _tracked(repo, wt, gitdir, base_sha)).items()]
    for path in await _untracked(repo, wt, gitdir):
        data = _content(wt / path)
        binary = _binary(data)
        result.append(Change(path, "A", 0 if binary else _lines(data), 0, binary, len(data)))
    return sorted(result, key=lambda c: c.path)


def _size(p: Path) -> int:
    try:
        return p.lstat().st_size
    except OSError:
        return 0


def _content(p: Path) -> bytes:
    """Содержимое файла; у символьной ссылки — куда она указывает (как это хранит git)."""
    try:
        return os.readlink(p).encode(errors="surrogateescape") if p.is_symlink() else p.read_bytes()
    except OSError:
        return b""


def _binary(data: bytes) -> bool:
    return b"\0" in data[:8000]


def _lines(data: bytes) -> int:
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def new_file_diff(path: str, data: bytes, symlink: bool = False) -> str:
    """Неотслеживаемый файл в виде diff от /dev/null — как его покажет git после коммита."""
    head = f"diff --git a/{path} b/{path}\nnew file mode {'120000' if symlink else '100644'}\n"
    if _binary(data):
        return head + f"Binary files /dev/null and b/{path} differ\n"
    if not data:
        return head
    text = data.decode(errors="replace")
    lines = text.split("\n")
    if text.endswith("\n"):
        lines.pop()
    body = "".join(f"+{line}\n" for line in lines)
    tail = "" if text.endswith("\n") else "\\ No newline at end of file\n"
    return head + f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + body + tail


async def full_diff(repo: Path, wt: Path, gitdir: Path, base_sha: str, file: str | None = None,
                    limit: int = DIFF_LIMIT) -> str:
    """Полный diff относительно базы плюс новые файлы. Целиком пишется в <run_dir>/diff.patch.

    Больше limit — DiffTooLarge: в приложении такой diff не показывают, его открывают локально."""
    verify_worktree(wt, gitdir)
    if file is not None and (file.startswith("/") or ".." in file.split("/")):
        raise GitError("файл вне копии")
    spec = ["--", file] if file else ["--"]
    out = await _git([*G(repo, wt, gitdir), "diff", "--no-ext-diff", "--no-textconv", "--no-color", base_sha,
                      *spec], "diff")
    text = out.decode(errors="replace")
    for path in await _untracked(repo, wt, gitdir):
        if file is None or path == file:
            p = wt / path
            text += new_file_diff(path, _content(p), p.is_symlink())
    if file is None:
        write_private(Path(wt).parent / "diff.patch", text)
    if len(text.encode()) > limit:
        raise DiffTooLarge(f"diff больше {limit // 1_000_000} МБ — откройте ветку локально")
    return text


def write_private(path: Path, text: str) -> None:
    """Записать файл, не проходя по ссылкам: новый файл с O_EXCL|O_NOFOLLOW и переименование поверх.
    Подложенная на месте файла ссылка заменяется сама, а не файл, на который она указывает."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def unsafe_name(path: str) -> bool:
    """Управляющие символы, разрывы строк (U+2028/2029) и знаки направления текста в имени файла."""
    return any(unicodedata.category(ch)[0] == "C" or unicodedata.category(ch) in ("Zl", "Zp") for ch in path)


# ── коммит, push, PR ────────────────────────────────────────────────────────

def commit_body(task: str, run_id: str) -> str:
    """Тело коммита: задача одной строкой, номер запуска и соавтор."""
    task = " ".join(task.split())
    return f"Task: {task[:200]}\nRun: {run_id}\n{CO_AUTHOR}"


def _check_files(files: Iterable[str]) -> list[str]:
    out = []
    for f in files:
        if not f or f.startswith("/") or ".." in f.split("/") or is_forbidden(f) or unsafe_name(f):
            raise GitError(f"этот файл не коммитится: {f!r}")
        out.append(f)
    if not out:
        raise GitError("нечего коммитить")
    return out


async def commit(repo: Path, wt: Path, gitdir: Path, files: Iterable[str], subject: str, body: str) -> str:
    """Коммит ровно перечисленных файлов, без хуков и подписи. Автор — глобальная личность git владельца."""
    wt = Path(wt)
    files = _check_files(files)
    if dirs := [f for f in files if (wt / f).is_dir() and not (wt / f).is_symlink()]:
        raise GitError(f"каталог вместо файла: {dirs[0]}")
    subject = " ".join(subject.split())
    if not subject:
        raise GitError("пустая тема коммита")
    if CO_AUTHOR not in body:
        body = f"{body.rstrip()}\n{CO_AUTHOR}".lstrip()
    g = G(repo, wt, gitdir)
    verify_worktree(wt, gitdir)
    await _git([*g, "add", "--", *files], "git add")
    staged = set(_z(await _git([*g, "diff", "--cached", "--name-only", "-z", "--no-ext-diff"], "индекс копии")))
    if extra := staged - set(files):
        raise GitError(f"в индексе лишнее: {', '.join(sorted(extra)[:5])}")
    verify_worktree(wt, gitdir)
    await _git([*g, "commit", "--no-verify", "--no-gpg-sign", "-m", subject, "-m", body], "коммит")
    return (await _git([*g, "rev-parse", "HEAD"], "коммит")).decode().strip()


def normalize(url: str) -> str:
    """Один вид для ssh и https: git@github.com:o/r.git, ssh://…, https://user@github.com/o/r/ → github.com/o/r."""
    url = url.strip()
    if m := re.fullmatch(r"[\w.-]+@([\w.-]+):(?!/)(.+)", url):          # scp-вид git@host:owner/repo
        host, path = m.groups()
    elif m := re.fullmatch(r"(?:ssh|git|https?|git\+ssh)://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+)", url):
        host, path = m.groups()
    else:                                                                  # локальный путь или file://
        return str(Path(url.removeprefix("file://")).expanduser().resolve())
    path = path.rstrip("/").removesuffix(".git").rstrip("/")
    return f"{host}/{path}".lower()


async def _remote_urls(repo: Path) -> list[str]:
    fetch_url = await _git([*M(repo), "remote", "get-url", "origin"], "адрес origin")
    push_urls = await _git([*M(repo), "remote", "get-url", "--push", "--all", "origin"], "адрес origin")
    return [fetch_url.decode().strip(), *push_urls.decode().split()]


def _push_refusal(branch: str, pin) -> str | None:
    if not BRANCH.fullmatch(branch or "") or ".." in branch or branch.endswith((".lock", "/", ".")):
        return "отправлять можно только ветки jarvis/…"
    if branch == _get(pin, "default_branch"):
        return "в основную ветку Jarvis не отправляет"
    if "+" in branch:
        return "принудительный push запрещён"
    return None


async def push(repo: Path, branch: str, pin) -> None:
    """Отправить ветку запуска в закреплённый origin. Из основного репозитория: его конфиг агенту не записать."""
    if reason := _push_refusal(branch, pin):
        raise PushRefused(reason)
    pinned = _get(pin, "repo_url") or ""
    if not pinned or any(normalize(u) != normalize(pinned) for u in await _remote_urls(repo)):
        raise PushRefused("origin не совпадает с закреплённым адресом репозитория")
    ref = f"refs/heads/{branch}"
    await _git([*M(repo), "push", "--no-verify", "--no-follow-tags", "--recurse-submodules=no", "origin",
                f"{ref}:{ref}"], "push")


async def _gh(args: list[str], what: str, cwd: Path | None = None) -> bytes:
    return await _git(["gh", *args], what, cwd=cwd, timeout=60.0)


async def repo_info(slug: str) -> dict:
    """Права владельца на репозиторий по входу gh: можно ли пушить, публичный ли он, чей."""
    if not SLUG.fullmatch(slug or ""):
        raise GitError(f"неверное имя репозитория: {slug!r}")
    data = json.loads(await _gh(["repo", "view", slug, "--json", "viewerPermission,visibility,owner"], "gh repo view"))
    owner = data.get("owner") or {}
    return {"can_push": data.get("viewerPermission") in PUSHERS,
            "visibility": str(data.get("visibility") or "").lower(),
            "owner": owner.get("login", "") if isinstance(owner, dict) else str(owner)}


async def open_pr(pin, branch: str, title: str, body_file: Path, cwd: Path | None = None) -> str:
    """Черновик PR из ветки запуска в основную. Только в репозиторий, куда владелец может пушить."""
    slug, base = _get(pin, "slug") or "", _get(pin, "default_branch") or ""
    if not _get(pin, "can_push"):
        raise PushRefused("в этот репозиторий нет прав на push — PR не создаётся")
    if not SLUG.fullmatch(slug) or not base or base.startswith("-"):
        raise PushRefused("у проекта не закреплены репозиторий и основная ветка")
    if reason := _push_refusal(branch, pin):
        raise PushRefused(reason)
    title = " ".join(title.split()) or branch
    out = await _gh(["pr", "create", f"--repo={slug}", f"--head={branch}", f"--base={base}", f"--title={title}",
                     f"--body-file={body_file}", "--draft"], "gh pr create", cwd=cwd)
    urls = re.findall(r"https://\S+", out.decode(errors="replace"))
    if not urls:
        raise GitError("gh не вернул адрес PR")
    return urls[-1]


async def discard(repo: Path, wt: Path, gitdir: Path | None, branch: str, pushed: bool) -> None:
    """Убрать копию; ветку удалить, если она не отправлена. Каждый шаг — как получится: мусор лучше не оставлять."""
    m = M(repo)
    if os.path.islink(wt):   # копию подменили ссылкой: убираем саму ссылку, git по ней не ходит
        with contextlib.suppress(OSError):
            os.unlink(wt)
    for argv in ([*m, "worktree", "unlock", str(wt)], [*m, "worktree", "remove", "--force", str(wt)]):
        try:
            await _exec(argv)
        except TimeoutError:
            pass
    if Path(wt).exists():  # remove не справился (например, подменённый .git) — убираем сами, ссылки не разыменуются
        await asyncio.to_thread(shutil.rmtree, wt, ignore_errors=True)
    await _exec([*m, "worktree", "prune"])
    if not pushed and BRANCH.fullmatch(branch or ""):
        await _exec([*m, "branch", "-D", branch])


# ── своя песочница ядра для проверки тестами ────────────────────────────────

def jail_ro(repo: Path, deps_targets: Iterable[Path] = ()) -> list[Path]:
    """Что песочнице проверки видно только для чтения: зависимости, база uv-python из pyvenv.cfg, ~/.nvm
    и .git репозитория (тесты, которые зовут git, работают; записать туда нельзя)."""
    out = [Path(p) for p in deps_targets]
    for venv in out:
        cfg = venv / "pyvenv.cfg"
        home = next((line.split("=", 1)[1].strip() for line in _read_lines(cfg) if line.split("=")[0].strip() == "home"),
                    "")
        if home:
            out.append(Path(home).parent)
    nvm = Path.home() / ".nvm"
    return [*out, *([nvm] if nvm.is_dir() else []), Path(repo) / ".git"]


def _read_lines(p: Path) -> list[str]:
    try:
        return p.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []


def jail_argv(wt: Path, run_dir: Path, ro: list[Path], cmd: str, *, path: str | None = None) -> list[str]:
    """bwrap без сети: всё только для чтения, пустой $HOME, запись — только в саму копию и в run_dir/tmp, run_dir/home.

    Саму папку запуска (родителя копии) не монтируем на запись: копия — отдельная точка монтирования, и
    переименовать её или подложить на её месте ссылку изнутри нельзя. Модели здесь нет."""
    home, wt, run_dir = str(Path.home()), str(wt), str(run_dir)
    argv = ["bwrap", "--die-with-parent", "--new-session", "--unshare-all",
            "--ro-bind", "/", "/", "--tmpfs", home, "--tmpfs", "/run", "--tmpfs", "/tmp",
            "--dev", "/dev", "--proc", "/proc", "--bind", wt, wt,
            "--bind", f"{run_dir}/tmp", f"{run_dir}/tmp", "--bind", f"{run_dir}/home", f"{run_dir}/home",
            "--ro-bind-try", f"{wt}/.git", f"{wt}/.git"]
    for p in ro:
        argv += ["--ro-bind-try", str(p), str(p)]
    env = {"PATH": path or os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
           "HOME": f"{run_dir}/home", "LANG": "C.UTF-8", "TMPDIR": f"{run_dir}/tmp", "PYTHONPATH": str(wt),
           "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_ADDOPTS": "-p no:cacheprovider",
           "npm_config_cache": f"{run_dir}/tmp/npm", "XDG_CACHE_HOME": f"{run_dir}/tmp/cache"}
    # первая строка — метка ядра: она в выводе раньше всего, что напечатает команда, значит, песочница поднялась
    return [*argv, "--chdir", wt, "/usr/bin/env", "-i", *(f"{k}={v}" for k, v in env.items()),
            "bash", "-c", f"printf '%s\\n' {JAIL_MARK}\n{cmd}"]


async def jail_run(argv: list[str], timeout: float = JAIL_TIMEOUT) -> tuple[int | None, str]:
    """Запустить команду песочницы: (код, конец вывода). Код None — не уложилась, вся группа убита.

    Команда из jail_argv начинается с метки ядра. Нет метки в самом начале вывода — bwrap не поднял песочницу:
    JailNotStarted. Что напечатала сама команда, на это не влияет: она выполняется только после метки."""
    marked = any(JAIL_MARK in a for a in argv)
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        start_new_session=True)
    buf, head = bytearray(), bytearray()
    want = len(JAIL_MARK) + 1

    async def drain() -> None:
        while chunk := await proc.stdout.read(65536):
            if len(head) < want:
                head.extend(chunk[:want - len(head)])
            buf.extend(chunk)
            del buf[:-OUTPUT_TAIL]
        await proc.wait()

    try:
        await asyncio.wait_for(drain(), timeout)
        code = proc.returncode
    except TimeoutError:
        code = None
    finally:
        if proc.returncode is None:
            _killpg(proc.pid)
            await proc.wait()
    text = buf.decode(errors="replace")
    if marked:
        if bytes(head) != f"{JAIL_MARK}\n".encode():
            raise JailNotStarted(text)
        text = text.removeprefix(f"{JAIL_MARK}\n")
    return code, text if code is not None else text + f"\n[остановлено: дольше {timeout:.0f} с]"
