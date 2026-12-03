"""Доступ для остальных: приглашение по коду, вход, роли, отзыв."""
import importlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

from jarvis.access import CODE_TTL, LOCK_SECONDS, MAX_FAILURES, Access, AccessError, digest, normalize

OWNER = {"Authorization": "Bearer t0k"}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def acc(tmp_path):
    clock = [1_795_000_000.0]
    db = sqlite3.connect(tmp_path / "a.db", isolation_level=None)
    return Access(db, clock=lambda: clock[0]), clock, db


def test_code_is_shown_once_and_only_its_hash_is_stored(acc):
    a, _, db = acc
    made = a.invite("  Маша   ", "resident")
    assert made["name"] == "Маша" and len(made["code"]) == 9 and made["code"][4] == "-"
    raw = str(db.execute("select * from access_invites").fetchall())
    assert normalize(made["code"]) not in raw and digest(normalize(made["code"])) in raw
    got = a.redeem(made["code"].lower().replace("-", " "))           # как человек набрал: строчными, с пробелом
    assert (got["name"], got["role"]) == ("Маша", "resident") and len(got["token"]) >= 40
    assert got["token"] not in str(db.execute("select * from access_users").fetchall())
    assert a.authenticate(got["token"]) == {"id": got["id"], "name": "Маша", "role": "resident"}
    with pytest.raises(AccessError):
        a.redeem(made["code"])                                           # код одноразовый


def test_code_expires(acc):
    a, clock, _ = acc
    made = a.invite("Гость", "simple")
    assert a.pending()[0]["name"] == "Гость"
    clock[0] += CODE_TTL + 1
    assert a.pending() == []
    with pytest.raises(AccessError, match="срок"):
        a.redeem(made["code"])


def test_guessing_codes_locks_the_door_for_a_minute(acc):
    a, clock, _ = acc
    made = a.invite("Гость", "simple")
    for _ in range(MAX_FAILURES):
        with pytest.raises(AccessError, match="не подошёл"):
            a.redeem("AAAA-AAAA")
    with pytest.raises(AccessError, match="через минуту"):
        a.redeem(made["code"])                                           # даже верный код ждёт
    clock[0] += LOCK_SECONDS + 1
    assert a.redeem(made["code"])["role"] == "simple"


def test_revoked_token_stops_working_at_once(acc):
    a, _, _ = acc
    got = a.redeem(a.invite("Маша", "resident")["code"])
    assert [u["name"] for u in a.users()] == ["Маша"]
    assert a.revoke(got["id"]) and not a.revoke(got["id"])
    assert a.authenticate(got["token"]) is None and a.users() == []
    assert a.authenticate("") is None and a.authenticate("чужой") is None


@pytest.mark.parametrize("name, role", [("", "resident"), ("я" * 41, "resident"), ("Маша", "admin"), ("Маша", "")])
def test_bad_invites_are_refused(acc, name, role):
    with pytest.raises(AccessError):
        acc[0].invite(name, role)


def test_last_seen_is_written_at_most_once_a_minute(acc):
    a, clock, db = acc
    got = a.redeem(a.invite("Маша", "resident")["code"])
    first = db.execute("select last_seen from access_users").fetchone()[0]
    clock[0] += 30
    a.authenticate(got["token"])
    assert db.execute("select last_seen from access_users").fetchone()[0] == first
    clock[0] += 60
    a.authenticate(got["token"])
    assert db.execute("select last_seen from access_users").fetchone()[0] == clock[0]


# --- через ядро -----------------------------------------------------------------------------------

class FakePanel:
    enabled = True

    def __init__(self):
        self.acted, self.said = [], []
        self._index = {"light.lamp": ({}, {}, "Зал", True), "switch.boiler": ({}, {}, "", False)}

    async def overview(self):
        items = [{"entity_id": "light.lamp", "control": True, "exposed": True, "secondary": False, "area": "Зал"},
                 {"entity_id": "switch.boiler", "control": True, "exposed": False, "secondary": False, "area": ""}]
        return {"url": "http://ha", "areas": ["Зал"], "rooms": [{"id": "hall", "name": "Зал"}], "items": items,
                "integrations": [{"title": "me@example.com"}], "discovered": [{"flow_id": "F"}]}

    def allowed(self, entity_id):
        return bool(self._index.get(entity_id, (0, 0, 0, False))[3])

    async def act(self, entity_id, action, value=None):
        self.acted.append(entity_id)
        return {"ok": True}

    async def say(self, entity_id, text):
        self.said.append(text)
        return {"ok": True}


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_API_TOKEN", "t0k")
    monkeypatch.setenv("JARVIS_SIMPLE_TOKEN", "")
    monkeypatch.setenv("JARVIS_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("JARVIS_DB", str(tmp_path / "j.db"))
    for name in ("TELEGRAM_BOT_TOKEN", "NTFY_URL", "HASS_URL", "HASS_TOKEN", "JARVIS_PC_CONTROL"):
        monkeypatch.setenv(name, "")
    import jarvis.api as api

    api = importlib.reload(api)
    api.panel = FakePanel()
    with TestClient(api.app) as client:
        yield api, client


def join(client, name, role):
    code = client.post("/access/invite", json={"name": name, "role": role}, headers=OWNER).json()["code"]
    return client.post("/access/redeem", json={"code": code}).json()


def test_only_the_owner_hands_out_access(core):
    _, client = core
    assert client.post("/access/invite", json={"name": "Маша", "role": "resident"}).status_code == 401
    masha = join(client, "Маша", "resident")
    assert client.post("/access/invite", json={"name": "Друг", "role": "resident"}, headers=bearer(masha["token"])).status_code == 403
    assert client.get("/access", headers=bearer(masha["token"])).status_code == 403
    listed = client.get("/access", headers=OWNER).json()
    assert [u["name"] for u in listed["users"]] == ["Маша"] and listed["roles"]["resident"] == "жилец"
    assert client.post("/access/invite", json={"name": "Х", "role": "admin"}, headers=OWNER).status_code == 400


def test_owner_phone_gets_its_own_revocable_owner_token(core):
    """Владелец подключает свой телефон кодом: главный токен из .env на телефон не попадает."""
    api, client = core
    phone = join(client, "Телефон владельца", "owner")
    assert phone["role"] == "owner" and phone["token"] != "t0k"
    me = bearer(phone["token"])
    assert client.get("/me", headers=me).json()["role"] == "owner"
    assert client.get("/journal", headers=me).status_code == 200                 # всё, что можно владельцу
    assert client.get("/access", headers=me).status_code == 200
    with client.websocket_connect(f"/events/ws?token={phone['token']}") as ws:
        assert ws.receive_json()["type"] == "hello"
        api.bus.publish({"type": "journal", "text": "личное"})
        assert ws.receive_json()["type"] == "journal"                       # владельцу идёт всё
        assert client.delete(f"/access/{phone['id']}", headers=OWNER).json() == {"ok": True}
        with pytest.raises(Exception):
            ws.receive_json()                                                # забрали — лента закрыта сразу
    assert client.get("/me", headers=me).status_code == 401
    assert client.get("/me", headers=OWNER).json()["role"] == "owner"           # главный токен работает как работал


def test_redeem_needs_no_token_but_a_valid_code(core):
    api, client = core
    assert client.post("/access/redeem", json={"code": "AAAA-AAAA"}).status_code == 403
    guest = join(client, "Планшет", "simple")
    me = client.get("/me", headers=bearer(guest["token"])).json()
    assert {k: me[k] for k in ("role", "user", "name")} == {"role": "simple", "user": "Планшет", "name": api.settings.assistant_name}
    assert "lan" in me                                              # домашний адрес ядра (или пусто)
    assert any(e["name"] == "access_redeem" for e in api.store.recent(5))


def test_resident_runs_the_house_but_not_the_assistant(core):
    api, client = core
    masha = bearer(join(client, "Маша", "resident")["token"])
    home = client.get("/home", headers=masha).json()
    assert [i["entity_id"] for i in home["items"]] == ["light.lamp", "switch.boiler"]   # весь дом
    assert home["integrations"] == [] and home["discovered"] == [] and home["url"] == "" and "example.com" not in str(home)
    assert client.post("/home/entity/switch.boiler", json={"action": "on"}, headers=masha).status_code == 200
    assert client.post("/home/entity/media_player.st/say", json={"text": "Ужин"}, headers=masha).status_code == 200
    assert client.get("/scenarios", headers=masha).status_code == 200
    assert client.get("/schedule", headers=masha).status_code == 200
    for method, path, body in [("post", "/chat", {"text": "привет"}), ("get", "/messages", None), ("get", "/journal", None),
                               ("get", "/status", None), ("post", "/scenarios", {"name": "Х", "phrases": ["а б"], "steps": [{"say": "в"}]}),
                               ("post", "/home/entity/light.lamp/expose", {"exposed": False}),
                               ("post", "/home/entity/light.lamp/settings", {"name": "Моя"}), ("get", "/confirmations", None),
                               ("delete", "/schedule/1", None)]:
        r = getattr(client, method)(path, headers=masha, **({"json": body} if body is not None else {}))
        assert r.status_code == 403, path
    pressed = next(e for e in api.store.recent(10) if e["name"] == "home_panel")
    assert pressed["user_id"].startswith("resident:") and "Маша" in pressed["payload"]   # кто нажал — видно


def test_invited_simple_profile_sees_only_what_is_open(core):
    api, client = core
    tablet = bearer(join(client, "Планшет", "simple")["token"])
    assert [i["entity_id"] for i in client.get("/home", headers=tablet).json()["items"]] == ["light.lamp"]
    assert client.post("/home/entity/switch.boiler", json={"action": "on"}, headers=tablet).status_code == 403
    assert client.get("/scenarios", headers=tablet).status_code == 403
    assert client.post("/home/entity/media_player.st/say", json={"text": "бу"}, headers=tablet).status_code == 403


def test_revoking_cuts_off_requests_and_the_live_feed(core):
    api, client = core
    masha = join(client, "Маша", "resident")
    with client.websocket_connect(f"/events/ws?token={masha['token']}") as ws:
        assert ws.receive_json()["type"] == "hello"
        api.bus.publish({"type": "journal", "text": "личное"})
        api.bus.publish({"type": "alert", "state": "ringing", "id": 1})
        assert ws.receive_json()["type"] == "alert"                          # журнал жильцу не идёт, будильник — идёт
        assert client.delete(f"/access/{masha['id']}", headers=OWNER).json() == {"ok": True}
        with pytest.raises(Exception):
            ws.receive_json()                                                # лента закрыта сразу
    assert client.get("/me", headers=bearer(masha["token"])).status_code == 401
    assert client.delete(f"/access/{masha['id']}", headers=OWNER).status_code == 404
    assert client.get("/access", headers=OWNER).json()["users"] == []


def test_parallel_requests_with_one_token_all_pass(core):
    """Найдено в браузере: из пяти одновременных запросов жильца один получал 401 — токен читался из SQLite
    в пуле потоков. Проверка доступа теперь идёт в цикле событий."""
    import concurrent.futures

    _, client = core
    masha = bearer(join(client, "Маша", "resident")["token"])
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda path: client.get(path, headers=masha).status_code,
                              ["/home", "/scenarios", "/schedule", "/me"] * 10))
    assert set(codes) == {200}


def test_tv_shows_a_qr_and_the_owner_phone_approves_it(acc):
    """Вход наоборот: телевизор показывает код, владелец подтверждает с телефона, телевизор забирает токен."""
    a, clock, _ = acc
    req = a.pair_start("Телевизор")
    assert a.pair_poll(req["secret"]) == {"state": "pending"}
    assert a.pair_info(req["code"].lower())["name"] == "Телевизор"
    with pytest.raises(AccessError):
        a.pair_approve(req["code"], "ТВ", "admin")
    made = a.pair_approve(req["code"], "ТВ в зале", "resident")
    with pytest.raises(AccessError, match="уже подключено"):
        a.pair_approve(req["code"], "ТВ", "owner")
    got = a.pair_poll(req["secret"])
    assert got["state"] == "approved" and got["role"] == "resident" and a.authenticate(got["token"])["name"] == "ТВ в зале"
    assert a.pair_poll(req["secret"]) == {"state": "expired"}                   # токен отдаётся один раз
    assert made["id"] == got["id"]
    old = a.pair_start("ТВ")
    clock[0] += 400
    assert a.pair_poll(old["secret"]) == {"state": "expired"}
    with pytest.raises(AccessError):
        a.pair_approve(old["code"], "ТВ", "owner")


def test_pairing_is_capped_and_only_the_owner_approves(core):
    _, client = core
    req = client.post("/access/pair/start", json={"name": "Телевизор"}).json()
    assert client.get(f"/access/pair/{req['code']}").status_code == 401
    assert client.get(f"/access/pair/{req['code']}", headers=OWNER).json()["name"] == "Телевизор"
    assert client.post("/access/pair/approve", json={"code": req["code"], "role": "owner"}).status_code == 401
    assert client.post("/access/pair/approve", json={"code": req["code"], "role": "owner"}, headers=OWNER).json()["ok"]
    tv = client.post("/access/pair/poll", json={"secret": req["secret"]}).json()
    assert client.get("/me", headers=bearer(tv["token"])).json()["role"] == "owner"
    for _ in range(8):
        client.post("/access/pair/start", json={"name": "x"})
    assert client.post("/access/pair/start", json={"name": "x"}).status_code == 429
