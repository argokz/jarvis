"""API запусков Claude Code: всё только владельцу; жильцу и простому профилю — 403, без токена — 401."""
import importlib
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis.coderun import CodeError

OWNER = {"Authorization": "Bearer t0k"}
SIMPLE = {"Authorization": "Bearer guest"}
RUN = {"id": "ab12cd34", "project": "proj", "state": "review", "confirm_id": "c1"}


class FakeRunner:
    """Подставной CodeRunner: проверяется только доступ и вид ответов API."""

    def __init__(self):
        self.calls = []

    def _run(self):
        return SimpleNamespace(public=lambda: dict(RUN), confirm_id="c1")

    async def recover(self):
        self.calls.append("recover")

    async def close(self):
        pass

    def available(self):
        return False, "выключены"

    def status(self):
        return {"available": False, "reason": "выключены"}

    def start_probe(self):
        self.calls.append("probe")

    def annotate(self, projects):
        return [{**p, "_code": {"pinned": False}} for p in projects]

    async def candidates(self):
        return [{"name": "proj"}]

    async def add_project(self, path, id=None, sensitive=False):
        return {"id": id or "proj", "path": path}

    def patch_project(self, project_id, changes, expected_hash):
        if expected_hash != "h1":
            raise CodeError(409, "настройки уже изменились")
        return {"id": project_id, **changes, "pin_hash": "h2"}

    def check_tests(self, project_id):
        self.calls.append(("check", project_id))

    def list(self, project=None, limit=30):
        return [self._run()]

    async def start(self, project_id, task, budget_usd=None):
        if task == "много":
            raise CodeError(429, "дневной потолок")
        return self._run()

    def active(self):
        return [dict(RUN)]

    def get(self, run_id):
        return self._run() if run_id == "ab12cd34" else None

    def steps(self, run_id, after=0):
        return [{"type": "code_step", "seq": after + 1}]

    async def diff(self, run_id, file=None, stat=False):
        if file == "big":
            raise CodeError(413, "diff больше 2 МБ — откройте ветку локально")
        return "diff --git a/x b/x\n"

    async def cancel(self, run_id):
        return self._run()

    async def follow_up(self, run_id, task, budget_usd=None):
        return self._run()

    async def propose(self, run_id, mode=None, subject=None):
        return self._run()

    async def discard(self, run_id):
        return self._run()


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_SIMPLE_TOKEN", "guest")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    api.runner = FakeRunner()
    with TestClient(api.app) as client:
        yield api, client


def resident(client) -> dict:
    code = client.post("/access/invite", json={"name": "Маша", "role": "resident"}, headers=OWNER).json()["code"]
    made = client.post("/access/redeem", json={"code": code}).json()
    return {"Authorization": f"Bearer {made['token']}"}


ENDPOINTS = [
    ("get", "/code/status", None),
    ("post", "/code/probe", None),
    ("get", "/projects", None),
    ("get", "/projects/candidates", None),
    ("post", "/projects", {"path": "/home/x/projects/proj"}),
    ("patch", "/projects/proj/code", {"test_cmd": "pytest -q", "expected_hash": "h1"}),
    ("post", "/projects/proj/check-tests", None),
    ("get", "/projects/proj/runs?limit=5", None),
    ("post", "/projects/proj/runs", {"task": "поправь README", "budget_usd": 1}),
    ("get", "/runs?active=1", None),
    ("get", "/runs?active=0&limit=5", None),
    ("get", "/runs/ab12cd34?after=3", None),
    ("get", "/runs/ab12cd34/diff?stat=1", None),
    ("post", "/runs/ab12cd34/cancel", None),
    ("post", "/runs/ab12cd34/continue", {"task": "ещё"}),
    ("post", "/runs/ab12cd34/propose", {"mode": "commit"}),
    ("post", "/runs/ab12cd34/discard", None),
]


@pytest.mark.parametrize("method, path, body", ENDPOINTS)
def test_every_code_endpoint_is_owner_only(core, method, path, body):
    api, client = core
    kw = {"json": body} if body is not None else {}
    masha = resident(client)
    assert getattr(client, method)(path, **kw).status_code == 401
    assert getattr(client, method)(path, headers={"Authorization": "Bearer nope"}, **kw).status_code == 401
    assert getattr(client, method)(path, headers=SIMPLE, **kw).status_code == 403
    assert getattr(client, method)(path, headers=masha, **kw).status_code == 403
    r = getattr(client, method)(path, headers=OWNER, **kw)
    assert 200 <= r.status_code < 300, (path, r.status_code, r.text)


def test_answers_and_error_codes(core):
    api, client = core
    assert client.post("/projects", json={"path": "/p"}, headers=OWNER).status_code == 201
    assert client.post("/projects/proj/runs", json={"task": "x"}, headers=OWNER).status_code == 202
    assert client.post("/projects/proj/runs", json={"task": "много"}, headers=OWNER).status_code == 429
    assert client.get("/runs/ab12cd34?after=3", headers=OWNER).json() == \
        {"run": RUN, "steps": [{"type": "code_step", "seq": 4}]}
    assert client.get("/runs/nope", headers=OWNER).status_code == 404
    diff = client.get("/runs/ab12cd34/diff", headers=OWNER)
    assert diff.headers["content-type"].startswith("text/plain") and diff.text.startswith("diff --git")
    big = client.get("/runs/ab12cd34/diff?file=big", headers=OWNER)
    assert big.status_code == 413 and "локально" in big.json()["detail"]
    assert client.post("/runs/ab12cd34/propose", json={}, headers=OWNER).json()["confirm_id"] == "c1"
    stale = client.patch("/projects/proj/code", json={"test_cmd": "x", "expected_hash": "old"}, headers=OWNER)
    assert stale.status_code == 409
    assert client.patch("/projects/proj/code", json={"test_cmd": "x"}, headers=OWNER).status_code == 422
    assert api.runner.calls[0] == "recover"


def test_hello_runs_only_for_the_owner_and_code_events_stay_with_the_owner(core):
    api, client = core
    masha = resident(client)["Authorization"].removeprefix("Bearer ")
    with client.websocket_connect("/events/ws?token=t0k") as owner, \
            client.websocket_connect(f"/events/ws?token={masha}") as res, \
            client.websocket_connect("/events/ws?token=guest") as simple:
        assert owner.receive_json() == {"type": "hello", "pending": [], "runs": [RUN]}
        assert res.receive_json() == {"type": "hello", "pending": []}
        assert simple.receive_json() == {"type": "hello", "pending": []}
        for event in ({"type": "code_run", "run": RUN}, {"type": "code_step", "run_id": "ab12cd34", "seq": 1},
                      {"type": "code_probe", "ok": True, "report": {}}, {"type": "code_check", "project": "proj"}):
            api.bus.publish(event)
        api.bus.publish({"type": "alert", "state": "ringing", "id": 1})
        api.bus.publish({"type": "home", "reload": True})
        assert [owner.receive_json()["type"] for _ in range(6)] == \
            ["code_run", "code_step", "code_probe", "code_check", "alert", "home"]
        assert res.receive_json()["type"] == "alert"          # всё про код до жильца не дошло
        assert simple.receive_json()["type"] == "home"        # и до простого профиля


# ── с настоящим CodeRunner ───────────────────────────────────────────────────

def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def real(tmp_path, monkeypatch):
    cfg = tmp_path / "gitconfig"
    cfg.write_text("[user]\n\tname = Owner\n\temail = owner@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    root = tmp_path / "projects"
    repo = root / "proj"
    repo.mkdir(parents=True)
    git("init", "-b", "main", cwd=repo)
    (repo / "README.md").write_text("x\n")
    git("add", ".", cwd=repo)
    git("commit", "-m", "init", cwd=repo)
    for name, value in (("JARVIS_API_TOKEN", "t0k"), ("JARVIS_VAULT", str(tmp_path / "vault")),
                        ("JARVIS_DB", str(tmp_path / "j.db")), ("JARVIS_CODE_ROOTS", str(root)),
                        ("JARVIS_RUNS_DIR", str(tmp_path / "runs")), ("JARVIS_CODE_ENABLED", "0")):
        monkeypatch.setenv(name, value)
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    with TestClient(api.app) as client:
        yield api, client, repo


def test_real_runner_pins_a_project_and_refuses_a_stale_hash(real):
    api, client, repo = real
    assert api.runner.s.runs_dir.is_relative_to(repo.parent.parent)       # не ~/.local/share
    status = client.get("/code/status", headers=OWNER).json()
    assert status["available"] is False and "JARVIS_CODE_ENABLED" in status["reason"]
    assert [c["name"] for c in client.get("/projects/candidates", headers=OWNER).json()] == ["proj"]
    made = client.post("/projects", json={"path": str(repo)}, headers=OWNER)
    assert made.status_code == 201 and made.json()["ship"] == "commit"
    assert client.post("/projects", json={"path": str(repo)}, headers=OWNER).status_code == 409
    assert client.post("/projects", json={"path": "/etc"}, headers=OWNER).status_code == 400
    listed = client.get("/projects", headers=OWNER).json()
    assert listed[0]["id"] == "proj" and listed[0]["_code"]["pinned"] is True
    pin_hash = listed[0]["_code"]["pin_hash"]
    stale = client.patch("/projects/proj/code", json={"test_cmd": "pytest -q", "expected_hash": "old"}, headers=OWNER)
    assert stale.status_code == 409
    ok = client.patch("/projects/proj/code", json={"test_cmd": "pytest -q", "expected_hash": pin_hash}, headers=OWNER)
    assert ok.status_code == 200 and ok.json()["test_cmd"] == "pytest -q" and ok.json()["pin_hash"] != pin_hash
    started = client.post("/projects/proj/runs", json={"task": "x"}, headers=OWNER)
    assert started.status_code == 403 and "выключены" in started.json()["detail"]
    assert client.get("/runs?active=1", headers=OWNER).json() == []
