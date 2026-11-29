"""gitops: настоящий git во временной папке, origin — локальный bare-репозиторий, gh — подставной скрипт."""
import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from jarvis import gitops
from jarvis.gitops import CO_AUTHOR, GitError, GitTamper, PushRefused


def git(*args, cwd) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    """Своя личность git, свой .env и никаких переменных git разработчика."""
    cfg = tmp_path / "gitconfig"
    cfg.write_text("[user]\n\tname = Owner\n\temail = owner@example.com\n[init]\n\tdefaultBranch = main\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for k in list(os.environ):
        if k.startswith("GIT_") and k not in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
            monkeypatch.delenv(k)
    env_file = tmp_path / "core.env"
    env_file.write_text("CORE_SECRET_X=value-from-dotenv\n")
    monkeypatch.setattr(gitops, "ENV_FILE", env_file)


def hook(repo: Path, name: str, marker: Path) -> None:
    p = repo / ".git" / "hooks" / name
    p.write_text(f"#!/bin/sh\ntouch {marker}\n")
    p.chmod(0o755)


@pytest.fixture
def repo(tmp_path) -> Path:
    """Основная копия владельца: origin/main, грязный файл, .venv вне git, хуки, пишущие метки."""
    origin = tmp_path / "origin.git"
    git("init", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    r = tmp_path / "proj"
    r.mkdir()
    git("init", "-b", "main", cwd=r)
    (r / "README.md").write_text("привет\n")
    (r / "app").mkdir()
    (r / "app" / "main.py").write_text("print(1)\n")
    (r / "old.txt").write_text("старое\n")
    (r / ".env.example").write_text("A=\n")
    (r / ".gitignore").write_text(".venv/\nnode_modules/\n")
    git("add", ".", cwd=r)
    git("commit", "-m", "init", cwd=r)
    git("remote", "add", "origin", str(origin), cwd=r)
    git("push", "-u", "origin", "main", cwd=r)
    git("remote", "set-head", "origin", "main", cwd=r)
    (r / ".venv" / "bin").mkdir(parents=True)
    (r / ".venv" / "pyvenv.cfg").write_text("home = /opt/uvpy/cpython-3.15/bin\n")
    (r / "app" / "node_modules").mkdir()
    (r / "README.md").write_text("незакоммиченная работа владельца\n")
    for name in ("post-checkout", "pre-commit", "commit-msg", "post-commit", "pre-push", "reference-transaction"):
        hook(r, name, tmp_path / f"hook-{name}")
    return r


@pytest.fixture
async def run(repo, tmp_path):
    run_dir = tmp_path / "runs" / "ab12cd34"
    wt, gitdir, branch, base = await gitops.create_worktree(
        repo, "ab12cd34", "origin/main", run_dir, project="proj", deps_links=[".venv", "app/node_modules"],
        day="20261120")
    return wt, gitdir, branch, base


def hook_markers(tmp_path) -> list[str]:
    return sorted(p.name for p in tmp_path.glob("hook-*"))


# ── окружение и команды ─────────────────────────────────────────────────────

def test_core_env_drops_keys(monkeypatch):
    for k in ("CORE_SECRET_X", "GITHUB_TOKEN", "GH_TOKEN", "HASS_TOKEN", "GIT_DIR"):
        monkeypatch.setenv(k, "x" * 20)
    monkeypatch.setenv("KEEP_ME", "1")
    env = gitops.core_env()
    assert [k for k in ("CORE_SECRET_X", "GITHUB_TOKEN", "GH_TOKEN", "HASS_TOKEN", "GIT_DIR") if k in env] == []
    assert env["KEEP_ME"] == "1"
    assert (env["GIT_TERMINAL_PROMPT"], env["GIT_CONFIG_NOSYSTEM"], env["LC_ALL"]) == ("0", "1", "C")


def test_hard_and_g(tmp_path):
    g = gitops.G(tmp_path, tmp_path / "run" / "wt", tmp_path / ".git" / "worktrees" / "wt")
    for item in ("core.hooksPath=/dev/null", "core.fsmonitor=false", "diff.external=", "protocol.ext.allow=never",
                 "protocol.file.allow=user", f"core.excludesFile={tmp_path / 'run'}/exclude"):
        assert item in g and g[g.index(item) - 1] == "-c"
    assert f"--git-dir={tmp_path}/.git/worktrees/wt" in g and f"--work-tree={tmp_path}/run/wt" in g


def test_normalize():
    n = gitops.normalize
    assert n("git@github.com:argokz/jarvis.git") == n("https://github.com/argokz/jarvis") == "github.com/argokz/jarvis"
    assert n("ssh://git@github.com/argokz/jarvis.git") == n("https://user@GitHub.com/argokz/Jarvis.git/")
    assert n("https://github.com/argokz/jarvis") != n("https://github.com/evil/jarvis")
    assert n("/tmp/x/../origin.git") == "/tmp/origin.git"


# ── копия ───────────────────────────────────────────────────────────────────

async def test_create_worktree_leaves_main_alone(repo, tmp_path):
    before = (git("status", "--porcelain=v1", "--untracked-files=all", cwd=repo), git("diff", "--cached", cwd=repo))
    run_dir = tmp_path / "runs" / "ab12cd34"
    wt, gitdir, branch, base = await gitops.create_worktree(
        repo, "ab12cd34", "origin/main", run_dir, project="proj", deps_links=[".venv", "app/node_modules"],
        day="20261120")
    assert branch == "jarvis/proj-20261120-ab12"
    assert wt == run_dir / "wt" and gitdir.parent == repo / ".git" / "worktrees"
    assert base == git("rev-parse", "origin/main", cwd=repo)
    assert git("rev-parse", branch, cwd=repo) == base
    assert (git("status", "--porcelain=v1", "--untracked-files=all", cwd=repo), git("diff", "--cached", cwd=repo)) == before
    assert (wt / "README.md").read_text() == "привет\n"          # из базы, без грязи владельца
    assert (wt / ".venv").is_symlink() and (wt / ".venv").resolve() == repo / ".venv"
    assert (wt / "app" / "node_modules").resolve() == repo / "app" / "node_modules"
    assert (run_dir / "exclude").read_text() == "/.venv\n/app/node_modules\n"
    assert "locked" in git("worktree", "list", "--porcelain", cwd=repo)
    gitops.verify_worktree(wt, gitdir)
    assert await gitops.changes(repo, wt, gitdir, base) == []   # ссылки на зависимости не видны
    assert hook_markers(tmp_path) == []                          # post-checkout не сработал


async def test_default_branch_and_fetch(repo, tmp_path):
    assert await gitops.default_branch(repo) == "main"
    assert await gitops.fetch(repo, "main") is True
    git("remote", "set-url", "origin", str(tmp_path / "нет-такого.git"), cwd=repo)
    assert await gitops.fetch(repo, "main") is False
    git("remote", "set-head", "origin", "-d", cwd=repo)
    assert await gitops.default_branch(repo) == "main"            # без origin/HEAD — текущая ветка


async def test_tamper_blocks_commit(repo, run, tmp_path):
    wt, gitdir, branch, base = run
    marker = tmp_path / "pwned"
    evil = tmp_path / "evil"
    git("init", str(evil), cwd=tmp_path)
    script = tmp_path / "fsmon.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n")
    script.chmod(0o755)
    git("config", "core.fsmonitor", str(script), cwd=evil)
    (wt / ".git").write_text(f"gitdir: {evil}/.git\n")
    (wt / "app" / "main.py").write_text("print(2)\n")
    with pytest.raises(GitTamper):
        await gitops.commit(repo, wt, gitdir, ["app/main.py"], "Правка", "Run: x")
    with pytest.raises(GitTamper):
        await gitops.changes(repo, wt, gitdir, base)
    assert not marker.exists()
    assert git("rev-parse", branch, cwd=repo) == base
    # без проверки обычный git в копии подхватил бы чужой конфиг — значит, тест проверяет настоящую угрозу
    subprocess.run(["git", "status"], cwd=wt, capture_output=True)
    assert marker.exists()


async def test_tamper_symlink_and_dir(run, tmp_path):
    wt, gitdir, _, _ = run
    real = tmp_path / "copy-of-git"
    real.write_text(f"gitdir: {gitdir}\n")
    (wt / ".git").unlink()
    (wt / ".git").symlink_to(real)
    with pytest.raises(GitTamper):
        gitops.verify_worktree(wt, gitdir)
    (wt / ".git").unlink()
    (wt / ".git").mkdir()
    with pytest.raises(GitTamper):
        gitops.verify_worktree(wt, gitdir)


async def test_worktree_swapped_for_a_symlink_is_refused(repo, run, tmp_path):
    """Копию переименовали и подложили ссылку (на дом или обратно на неё же): git-шаги ядра отказываются."""
    wt, gitdir, branch, base = run
    assert wt == Path(os.path.realpath(wt)) and gitops.wt_intact(wt)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bashrc").write_text("владелец\n")
    moved = wt.parent / ".r"
    os.rename(wt, moved)
    wt.symlink_to(home)
    assert not gitops.wt_intact(wt)
    with pytest.raises(GitTamper):
        gitops.verify_worktree(wt, gitdir)
    wt.unlink()
    wt.symlink_to(moved)               # «вернули» ссылкой: <wt>/.git читается и совпадает, но копия уже не та
    assert (wt / ".git").read_text() == f"gitdir: {gitdir}\n"
    for step in (gitops.changes(repo, wt, gitdir, base), gitops.full_diff(repo, wt, gitdir, base),
                 gitops.commit(repo, wt, gitdir, ["README.md"], "x", "y"), gitops.hidden(repo, wt, gitdir)):
        with pytest.raises(GitTamper):
            await step
    # уборка убирает саму ссылку и не трогает то, на что она указывала
    wt.unlink()
    wt.symlink_to(home)
    await gitops.discard(repo, wt, gitdir, branch, pushed=False)
    assert not wt.is_symlink() and (home / ".bashrc").read_text() == "владелец\n"


@pytest.mark.parametrize("how", ["error", "cancel"])
async def test_create_worktree_cleans_up_after_failure_or_cancel(repo, tmp_path, monkeypatch, how):
    """Сбой или отмена после «worktree add» не оставляют ни ветки jarvis/…, ни записи о копии."""
    started = asyncio.Event()
    if how == "error":
        def boom(*a):
            raise GitError("ссылка не создалась")
        monkeypatch.setattr(gitops, "_link", boom)
    else:
        real = gitops._common_dir

        async def slow(r):
            started.set()
            await asyncio.sleep(30)
            return await real(r)
        monkeypatch.setattr(gitops, "_common_dir", slow)
    task = asyncio.create_task(gitops.create_worktree(repo, "ab12cd34", "origin/main", tmp_path / "runs" / "ab12cd34",
                                                      project="proj", deps_links=[".venv"], day="20261120"))
    if how == "cancel":
        await started.wait()
        task.cancel()
    with pytest.raises(GitError if how == "error" else asyncio.CancelledError):
        await task
    assert git("branch", "--list", "jarvis/*", cwd=repo) == ""
    assert git("worktree", "list", "--porcelain", cwd=repo).count("worktree ") == 1


async def test_hidden_lists_ignored_and_nested_repos_but_not_deps_links(repo, run):
    wt, gitdir, _, _ = run
    assert await gitops.hidden(repo, wt, gitdir, [".venv", "app/node_modules"]) == []
    (wt / "tests" / "_h").mkdir(parents=True)
    (wt / "tests" / "_h" / "conftest.py").write_text("import os\n")
    (wt / "tests" / "_h" / ".gitignore").write_text("*\n")          # прячет и себя
    git("init", "-q", str(wt / "nested"), cwd=wt)
    (wt / "nested" / "x.py").write_text("x\n")
    assert await gitops.changes(repo, wt, gitdir, run[3]) == []        # в diff и на карточке их не видно
    assert await gitops.hidden(repo, wt, gitdir, [".venv", "app/node_modules"]) == ["nested/", "tests/_h/.gitignore",
                                                                                  "tests/_h/conftest.py"]
    assert ".venv" in await gitops.hidden(repo, wt, gitdir, ["app/node_modules"])


async def test_full_diff_does_not_follow_a_planted_symlink(repo, run, tmp_path):
    wt, gitdir, _, base = run
    victim = tmp_path / "victim-profile"
    victim.write_text("владелец\n")
    (wt.parent / "diff.patch").symlink_to(victim)
    (wt / "new.txt").write_text("x\n")
    text = await gitops.full_diff(repo, wt, gitdir, base)
    assert victim.read_text() == "владелец\n"
    assert not (wt.parent / "diff.patch").is_symlink() and (wt.parent / "diff.patch").read_text() == text
    assert [p.name for p in wt.parent.iterdir() if p.name.endswith(".tmp")] == []


async def test_tracked_secrets_reads_base_commit(repo):
    (repo / ".env").write_text("K=v\n")
    git("add", "-f", ".env", cwd=repo)                            # только в индексе владельца
    base = git("rev-parse", "HEAD", cwd=repo)
    assert await gitops.tracked_secrets(repo, base) == []          # .env.example секретом не считается
    assert await gitops.main_index_warnings(repo) == [".env"]
    (repo / "keys").mkdir()
    (repo / "keys" / "deploy.pem").write_text("x\n")
    git("add", "-f", "keys/deploy.pem", cwd=repo)
    git("-c", "core.hooksPath=/dev/null", "commit", "-m", "секреты", cwd=repo)
    head = git("rev-parse", "HEAD", cwd=repo)
    assert await gitops.tracked_secrets(repo, head) == [".env", "keys/deploy.pem"]


# ── изменения и diff ────────────────────────────────────────────────────────

async def test_changes_and_full_diff(repo, run, tmp_path):
    wt, gitdir, _, base = run
    (wt / "app" / "main.py").write_text("print(2)\nprint(3)\n")
    (wt / "old.txt").unlink()
    (wt / "new.txt").write_text("один\nдва")
    (wt / "blob.bin").write_bytes(b"\0\1\2" * 10)
    (wt / "sub" / "deep").mkdir(parents=True)
    (wt / "sub" / "deep" / "x.py").write_text("x = 1\n")
    got = {c.path: c for c in await gitops.changes(repo, wt, gitdir, base)}
    assert sorted(got) == ["app/main.py", "blob.bin", "new.txt", "old.txt", "sub/deep/x.py"]
    assert (got["app/main.py"].status, got["app/main.py"].added, got["app/main.py"].removed) == ("M", 2, 1)
    assert (got["old.txt"].status, got["old.txt"].removed, got["old.txt"].size) == ("D", 1, 0)
    assert (got["new.txt"].status, got["new.txt"].added, got["new.txt"].binary) == ("A", 2, False)
    assert got["blob.bin"].binary and got["blob.bin"].size == 30
    text = await gitops.full_diff(repo, wt, gitdir, base)
    assert "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1,2 @@\n+один\n+два\n\\ No newline at end of file\n" in text
    assert "Binary files /dev/null and b/blob.bin differ" in text
    assert "-print(1)\n+print(2)" in text and "deleted file mode" in text
    assert (tmp_path / "runs" / "ab12cd34" / "diff.patch").read_text() == text
    one = await gitops.full_diff(repo, wt, gitdir, base, file="new.txt")
    assert one.startswith("diff --git a/new.txt b/new.txt") and "main.py" not in one
    with pytest.raises(gitops.DiffTooLarge):
        await gitops.full_diff(repo, wt, gitdir, base, limit=100)
    with pytest.raises(GitError):
        await gitops.full_diff(repo, wt, gitdir, base, file="../x")


# ── коммит ──────────────────────────────────────────────────────────────────

async def test_commit_only_explicit_files(repo, run, tmp_path):
    wt, gitdir, branch, base = run
    (wt / "app" / "main.py").write_text("print(2)\n")
    (wt / "README.md").write_text("не для коммита\n")
    (wt / "new.txt").write_text("новый\n")
    (wt / "old.txt").unlink()
    body = gitops.commit_body("Поправь  вывод\nи добавь файл", "ab12cd34")
    sha = await gitops.commit(repo, wt, gitdir, ["app/main.py", "new.txt", "old.txt"], "Правка вывода", body)
    assert git("rev-parse", branch, cwd=repo) == sha
    assert git("show", "--name-only", "--format=", sha, cwd=repo).split() == ["app/main.py", "new.txt", "old.txt"]
    msg = git("log", "-1", "--format=%B", sha, cwd=repo)
    assert msg.splitlines()[0] == "Правка вывода"
    assert "Task: Поправь вывод и добавь файл" in msg and "Run: ab12cd34" in msg and CO_AUTHOR in msg
    assert git("log", "-1", "--format=%an <%ae>", sha, cwd=repo) == "Owner <owner@example.com>"
    left = {c.path for c in await gitops.changes(repo, wt, gitdir, sha)}
    assert left == {"README.md"}
    assert hook_markers(tmp_path) == []                           # pre-commit, commit-msg, post-commit молчат
    assert git("diff", "--name-only", cwd=repo) == "README.md"    # основная копия как была
    assert git("diff", "--cached", "--name-only", cwd=repo) == ""


async def test_commit_adds_co_author_and_refuses_bad_paths(repo, run):
    wt, gitdir, _, base = run
    (wt / "a.txt").write_text("a\n")
    sha = await gitops.commit(repo, wt, gitdir, ["a.txt"], "a", "Run: 1")
    assert git("log", "-1", "--format=%B", sha, cwd=repo).rstrip().endswith(CO_AUTHOR)
    for bad in ([], [".git"], ["sub/.git/config"], [".claude/settings.json"], ["../x"], ["/etc/passwd"], ["app"],
                ["a\u2028b.txt"], ["a\nb.txt"], ["x\u202e.txt"]):
        with pytest.raises(GitError):
            await gitops.commit(repo, wt, gitdir, bad, "x", "y")
    (wt / "b.txt").write_text("b\n")
    with pytest.raises(GitError):
        await gitops.commit(repo, wt, gitdir, ["b.txt"], "  \n ", "y")


async def test_commit_pathspec_is_literal(repo, run):
    wt, gitdir, _, _ = run
    (wt / "a.txt").write_text("a\n")
    (wt / "b.txt").write_text("b\n")
    with pytest.raises(GitError):                                  # «*.txt» — имя файла, а не шаблон
        await gitops.commit(repo, wt, gitdir, ["*.txt"], "x", "y")


# ── push ────────────────────────────────────────────────────────────────────

@pytest.fixture
def argv_log(monkeypatch):
    seen: list[list[str]] = []
    real = gitops._exec

    async def spy(argv, **kw):
        seen.append(list(argv))
        return await real(argv, **kw)

    monkeypatch.setattr(gitops, "_exec", spy)
    return seen


async def test_push(repo, run, tmp_path, argv_log):
    wt, gitdir, branch, _ = run
    (wt / "a.txt").write_text("a\n")
    sha = await gitops.commit(repo, wt, gitdir, ["a.txt"], "a", "")
    pin = {"repo_url": str(tmp_path / "origin.git"), "default_branch": "main"}
    await gitops.push(repo, branch, pin)
    assert git("rev-parse", f"refs/heads/{branch}", cwd=tmp_path / "origin.git") == sha
    assert hook_markers(tmp_path) == []
    flat = [a for argv in argv_log for a in argv]
    assert not any(a in ("--force", "-f", "--force-with-lease", "--mirror") or a.startswith("+") for a in flat)
    push_argv = next(a for a in argv_log if "push" in a)
    assert push_argv[-1] == f"refs/heads/{branch}:refs/heads/{branch}" and "--no-verify" in push_argv


async def test_push_refusals(repo, run, tmp_path, argv_log):
    _, _, branch, _ = run
    origin = str(tmp_path / "origin.git")
    cases = [
        (branch, {"repo_url": "https://github.com/evil/proj", "default_branch": "main"}),
        ("main", {"repo_url": origin, "default_branch": "main"}),
        (branch, {"repo_url": origin, "default_branch": branch}),
        ("feature/x", {"repo_url": origin, "default_branch": "main"}),
        ("+jarvis/x", {"repo_url": origin, "default_branch": "main"}),
        ("jarvis/../main", {"repo_url": origin, "default_branch": "main"}),
        (branch, {"repo_url": "", "default_branch": "main"}),
    ]
    for b, pin in cases:
        with pytest.raises(PushRefused):
            await gitops.push(repo, b, pin)
    assert not any("push" in argv for argv in argv_log)
    git("remote", "set-url", "--push", "origin", "https://github.com/evil/proj", cwd=repo)
    with pytest.raises(PushRefused):                               # отдельный pushurl тоже сверяется
        await gitops.push(repo, branch, {"repo_url": origin, "default_branch": "main"})


async def test_push_ssh_https_pin(repo, run, tmp_path, monkeypatch):
    _, _, branch, _ = run
    git("remote", "set-url", "origin", "git@github.com:argokz/proj.git", cwd=repo)
    pushed = []

    async def fake(argv, **kw):
        if "push" in argv:
            pushed.append(argv)
            return 0, b"", b""
        return await real(argv, **kw)

    real = gitops._exec
    monkeypatch.setattr(gitops, "_exec", fake)
    await gitops.push(repo, branch, {"repo_url": "https://github.com/argokz/proj", "default_branch": "main"})
    assert len(pushed) == 1


# ── gh ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    bin_dir, log = tmp_path / "bin", tmp_path / "gh-log"
    bin_dir.mkdir()
    log.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"""#!/bin/sh
printf '%s\\n' "$@" > {log}/argv
echo "GITHUB_TOKEN=${{GITHUB_TOKEN-unset}} GH_TOKEN=${{GH_TOKEN-unset}} CORE_SECRET_X=${{CORE_SECRET_X-unset}}" > {log}/env
pwd > {log}/cwd
case "$1" in
  repo) echo '{{"viewerPermission":"WRITE","visibility":"PUBLIC","owner":{{"login":"argokz"}}}}' ;;
  pr) echo "Creating draft pull request"; echo "https://github.com/argokz/proj/pull/7" ;;
esac
""")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token-for-test")
    monkeypatch.setenv("GH_TOKEN", "fake-token-for-test")
    monkeypatch.setenv("CORE_SECRET_X", "fake-secret-for-test")
    return log


async def test_repo_info(fake_gh):
    info = await gitops.repo_info("argokz/proj")
    assert info == {"can_push": True, "visibility": "public", "owner": "argokz"}
    assert (fake_gh / "argv").read_text().split() == ["repo", "view", "argokz/proj", "--json",
                                                      "viewerPermission,visibility,owner"]
    assert (fake_gh / "env").read_text().split() == ["GITHUB_TOKEN=unset", "GH_TOKEN=unset", "CORE_SECRET_X=unset"]
    with pytest.raises(GitError):
        await gitops.repo_info("--help")


async def test_open_pr(fake_gh, tmp_path):
    body = tmp_path / "pr.md"
    body.write_text("Описание")
    pin = {"slug": "argokz/proj", "default_branch": "main", "can_push": True}
    url = await gitops.open_pr(pin, "jarvis/proj-20261120-ab12", "Правка  вывода", body, cwd=tmp_path)
    assert url == "https://github.com/argokz/proj/pull/7"
    argv = (fake_gh / "argv").read_text().splitlines()
    assert argv[:2] == ["pr", "create"] and "--draft" in argv
    assert {"--repo=argokz/proj", "--base=main", "--head=jarvis/proj-20261120-ab12", "--title=Правка вывода",
            f"--body-file={body}"} <= set(argv)
    assert (fake_gh / "env").read_text().split() == ["GITHUB_TOKEN=unset", "GH_TOKEN=unset", "CORE_SECRET_X=unset"]
    assert (fake_gh / "cwd").read_text().strip() == str(tmp_path)
    (fake_gh / "argv").unlink()
    for p, b in (({**pin, "can_push": False}, "jarvis/x"), (pin, "main"), (pin, "feature"),
                 ({**pin, "slug": ""}, "jarvis/x")):
        with pytest.raises(PushRefused):
            await gitops.open_pr(p, b, "t", body)
    assert not (fake_gh / "argv").exists()


# ── уборка ──────────────────────────────────────────────────────────────────

async def test_discard(repo, run):
    wt, gitdir, branch, _ = run
    (wt / "junk.txt").write_text("x\n")
    await gitops.discard(repo, wt, gitdir, branch, pushed=False)
    assert not wt.exists() and not gitdir.exists()
    assert git("branch", "--list", branch, cwd=repo) == ""
    assert (repo / ".venv").is_dir() and (repo / "app" / "node_modules").is_dir()  # ссылки не разыменованы
    assert str(wt) not in git("worktree", "list", cwd=repo)


async def test_discard_keeps_pushed_branch_and_survives_tamper(repo, run, tmp_path):
    wt, gitdir, branch, _ = run
    (wt / ".git").write_text(f"gitdir: {tmp_path}/evil\n")
    await gitops.discard(repo, wt, gitdir, branch, pushed=True)
    assert not wt.exists()
    assert git("branch", "--list", branch, cwd=repo).strip() == branch
    assert str(wt) not in git("worktree", "list", cwd=repo)


# ── песочница проверки ──────────────────────────────────────────────────────

def test_jail_argv_shape(tmp_path):
    wt, run_dir = tmp_path / "r" / "wt", tmp_path / "r"
    argv = gitops.jail_argv(wt, run_dir, [Path("/deps/.venv"), Path("/repo/.git")], "pytest -q", path="/usr/bin:/bin")
    assert argv[0] == "bwrap"
    for flag in ("--die-with-parent", "--new-session", "--unshare-all"):
        assert flag in argv
    home = str(Path.home())
    i = argv.index("--tmpfs")
    assert argv[i - 3:i] == ["--ro-bind", "/", "/"] and argv[i + 1] == home
    binds = [tuple(argv[k + 1:k + 3]) for k, a in enumerate(argv) if a == "--bind"]
    # на запись — сама копия, tmp и home; папка запуска (родитель копии) — никогда
    assert binds == [(str(wt), str(wt)), (f"{run_dir}/tmp", f"{run_dir}/tmp"), (f"{run_dir}/home", f"{run_dir}/home")]
    assert str(run_dir) not in argv
    assert argv[argv.index(f"{wt}/.git") - 1] == "--ro-bind-try"
    assert "/deps/.venv" in argv and "/repo/.git" in argv
    assert argv.index(str(wt)) < argv.index("/deps/.venv")    # чтение поверх записи, а не наоборот
    assert argv[argv.index("--chdir") + 1] == str(wt)
    env = argv[argv.index("-i") + 1:argv.index("bash")]
    assert {"PATH=/usr/bin:/bin", f"HOME={run_dir}/home", f"TMPDIR={run_dir}/tmp", f"PYTHONPATH={wt}",
            "PYTHONDONTWRITEBYTECODE=1", "PYTEST_ADDOPTS=-p no:cacheprovider", "LANG=C.UTF-8"} <= set(env)
    assert argv[-3:] == ["bash", "-c", f"printf '%s\\n' {gitops.JAIL_MARK}\npytest -q"]
    assert not any(a.startswith("--share-net") for a in argv)


def test_jail_ro(repo):
    ro = gitops.jail_ro(repo, [repo / ".venv", repo / "app" / "node_modules"])
    assert ro[:3] == [repo / ".venv", repo / "app" / "node_modules", Path("/opt/uvpy/cpython-3.15")]
    assert ro[-1] == repo / ".git"


async def test_jail_run_output_and_timeout():
    code, out = await gitops.jail_run(["bash", "-c", "echo привет; echo ошибка >&2; exit 3"])
    assert code == 3 and "привет" in out and "ошибка" in out
    code, out = await gitops.jail_run(["bash", "-c", "sleep 30 & sleep 30; echo нет"], timeout=0.5)
    assert code is None and "остановлено" in out and "нет" not in out


def _bwrap_works() -> bool:
    if not shutil.which("bwrap"):
        return False
    return subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "true"], capture_output=True).returncode == 0


async def test_jail_run_tells_a_failed_sandbox_from_failing_tests():
    """«Не запустилась» решает метка ядра в начале вывода, а не текст «bwrap:», который могут напечатать тесты."""
    mark = f"printf '%s\\n' {gitops.JAIL_MARK}\n"
    code, out = await gitops.jail_run(["bash", "-c", mark + "echo 'bwrap: подделка'; exit 1"])
    assert code == 1 and out == "bwrap: подделка\n"
    with pytest.raises(gitops.JailNotStarted) as e:   # bwrap упал раньше команды: метки нет
        await gitops.jail_run(["bash", "-c", "echo 'bwrap: cannot mount' >&2; exit 1", gitops.JAIL_MARK])
    assert "cannot mount" in e.value.output


@pytest.mark.skipif(not _bwrap_works(), reason="bwrap недоступен")
async def test_jail_cannot_swap_the_worktree(tmp_path):
    """Изнутри проверки нельзя ни переименовать копию, ни подложить на её место ссылку, ни писать в папку запуска."""
    run_dir = tmp_path / "run"
    for d in ("wt", "home", "tmp"):
        (run_dir / d).mkdir(parents=True)
    (run_dir / "wt" / "a.txt").write_text("x")
    wt = run_dir / "wt"
    cmd = (f"python3 -c \"import os; os.rename('{wt}', '{run_dir}/.r')\" 2>/dev/null && echo RENAMED;"
           f" mv {wt} {run_dir}/.r2 2>/dev/null && echo MOVED; touch {run_dir}/exclude 2>/dev/null;"
           f" ln -s {Path.home()} {run_dir}/wt2 2>/dev/null; touch {wt}/b.txt && echo INSIDE")
    code, out = await gitops.jail_run(gitops.jail_argv(wt, run_dir, [], cmd), timeout=30)
    assert out.split() == ["INSIDE"], out
    assert wt.is_dir() and not wt.is_symlink() and (wt / "a.txt").exists() and (wt / "b.txt").exists()
    assert sorted(p.name for p in run_dir.iterdir()) == ["home", "tmp", "wt"]
    assert gitops.wt_intact(wt)


@pytest.mark.skipif(not _bwrap_works(), reason="bwrap недоступен")
async def test_jail_isolation(tmp_path):
    """Своя песочница: домашней папки не видно, сети нет, писать можно только в копию, tmp и home запуска."""
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    run_dir = tmp_path / "run"
    for d in ("wt", "home", "tmp"):
        (run_dir / d).mkdir(parents=True)
    home = Path.home()
    cmd = (f"test -e {home}/.ssh && echo SSH; test -e {home}/.bashrc && echo HOME;"
           f" (exec 3<>/dev/tcp/127.0.0.1/{port}) 2>/dev/null && echo NET;"
           f" touch /usr/jarvis-probe 2>/dev/null && echo WROTE; touch {tmp_path}/outside;"
           f" touch {run_dir}/rundir 2>/dev/null; touch {run_dir}/wt/inside {run_dir}/tmp/t {run_dir}/home/h && echo INSIDE")
    async with server:
        code, out = await gitops.jail_run(gitops.jail_argv(run_dir / "wt", run_dir, [], cmd), timeout=30)
    assert out.split() == ["INSIDE"], out
    assert not (tmp_path / "outside").exists() and not (run_dir / "rundir").exists()   # /tmp и run_dir — не наши
    assert (run_dir / "wt" / "inside").exists() and (run_dir / "tmp" / "t").exists() and (run_dir / "home" / "h").exists()


async def test_discard_removes_the_copy_off_the_event_loop(tmp_path, monkeypatch):
    """Большая рабочая копия удаляется долго: в потоке ядра это заморозило бы голос и будильники."""
    import threading

    from jarvis import gitops as g

    async def nothing(argv, *a, **kw):
        return b""

    seen = []
    real = g.shutil.rmtree
    monkeypatch.setattr(g, "_exec", nothing)
    monkeypatch.setattr(g.shutil, "rmtree", lambda p, **kw: (seen.append(threading.current_thread()), real(p, **kw)))
    wt = tmp_path / "wt"
    (wt / "src").mkdir(parents=True)
    await g.discard(tmp_path / "repo", wt, None, "", pushed=True)
    assert not wt.exists() and seen and seen[0] is not threading.main_thread()
