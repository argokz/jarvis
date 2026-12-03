"""Доступ для остальных: владелец приглашает человека или устройство по одноразовому коду и может забрать доступ.

Владелец входит своим токеном из .env — он здесь не хранится и отозвать его отсюда нельзя.
Остальные получают от владельца код на несколько минут, меняют его в приложении на постоянный токен и
дальше ходят с ним. В базе лежат только хэши: ни код, ни токен из неё не прочитать.

Роли: owner — ещё одно устройство самого владельца (телефон): всё то же, что с токеном из .env, но со своим
токеном, который можно забрать отдельно, а главный токен на устройство не попадает;
resident — жилец (весь дом и сценарии, без настроек и разговора с ассистентом);
simple — простой профиль (только то, что владелец открыл ассистенту, крупными плитками).
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

ROLES = {"owner": "владелец", "resident": "жилец", "simple": "простой"}
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # без 0/O, 1/I/L: код диктуют и набирают руками
CODE_LENGTH = 8
CODE_TTL = 600.0        # приглашение живёт десять минут
MAX_FAILURES = 5        # неверных кодов подряд, после которых вход закрыт на минуту
LOCK_SECONDS = 60.0
SEEN_EVERY = 60.0       # как часто записывать «был в сети»
PAIR_TTL = 300.0        # QR на экране телевизора живёт пять минут, потом меняется
MAX_PAIRS = 8           # столько устройств могут ждать подтверждения одновременно


class AccessError(Exception):
    pass


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def normalize(code: str) -> str:
    """Код так, как его мог набрать человек: без пробелов и дефисов, заглавными."""
    return "".join(c for c in str(code).upper() if c.isalnum())


class Access:
    def __init__(self, db, clock=time.time):
        self.db, self._clock = db, clock
        self._failures, self._locked_until = 0, 0.0
        self._pairs: dict[str, dict] = {}   # код с экрана устройства → кто ждёт и что ему выдано (только в памяти)
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS access_users(
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
                created REAL NOT NULL, last_seen REAL NOT NULL DEFAULT 0, revoked REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS access_invites(
                code_hash TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, expires REAL NOT NULL);
            """
        )

    # --- владелец ---------------------------------------------------------------------------------
    def invite(self, name: str, role: str) -> dict:
        """Одноразовый код для нового человека или устройства. Сам код возвращается один раз — в базе его нет."""
        name = " ".join(str(name).split())
        if not 1 <= len(name) <= 40:
            raise AccessError("имя: от одного до сорока знаков")
        if role not in ROLES:
            raise AccessError(f"роль: {' или '.join(ROLES)}")
        now = self._clock()
        self.db.execute("DELETE FROM access_invites WHERE expires < ?", (now,))
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        self.db.execute("INSERT INTO access_invites(code_hash, name, role, expires) VALUES(?,?,?,?)",
                        (digest(code), name, role, now + CODE_TTL))
        return {"code": f"{code[:4]}-{code[4:]}", "name": name, "role": role, "expires": now + CODE_TTL}

    def users(self) -> list[dict]:
        """Все, кому выдан доступ и у кого он не отозван; новые — первыми."""
        rows = self.db.execute("SELECT id, name, role, created, last_seen FROM access_users WHERE revoked = 0 "
                               "ORDER BY id DESC").fetchall()
        return [dict(zip(("id", "name", "role", "created", "last_seen"), r)) for r in rows]

    def pending(self) -> list[dict]:
        """Приглашения, которыми ещё не воспользовались (без самих кодов)."""
        rows = self.db.execute("SELECT name, role, expires FROM access_invites WHERE expires >= ? ORDER BY expires",
                               (self._clock(),)).fetchall()
        return [dict(zip(("name", "role", "expires"), r)) for r in rows]

    def revoke(self, user_id: int) -> bool:
        """Забрать доступ. Токен перестаёт работать сразу; запись остаётся в базе как след, кому доступ выдавался."""
        cur = self.db.execute("UPDATE access_users SET revoked = ? WHERE id = ? AND revoked = 0", (self._clock(), user_id))
        return cur.rowcount > 0

    def cancel_invites(self) -> int:
        return self.db.execute("DELETE FROM access_invites").rowcount

    # --- гость ------------------------------------------------------------------------------------
    def redeem(self, code: str) -> dict:
        """Обменять код на постоянный токен. Код сгорает; пять промахов подряд закрывают вход на минуту."""
        now = self._clock()
        if now < self._locked_until:
            raise AccessError("слишком много неверных кодов — попробуйте через минуту")
        row = self.db.execute("SELECT name, role, expires FROM access_invites WHERE code_hash = ?",
                              (digest(normalize(code)),)).fetchone()
        if row is None or row[2] < now:
            self._failures += 1
            if self._failures >= MAX_FAILURES:
                self._failures, self._locked_until = 0, now + LOCK_SECONDS
            raise AccessError("код не подошёл или его срок вышел — попросите у владельца новый")
        self._failures = 0
        self.db.execute("DELETE FROM access_invites WHERE code_hash = ?", (digest(normalize(code)),))
        token = secrets.token_urlsafe(32)
        cur = self.db.execute("INSERT INTO access_users(name, role, token_hash, created, last_seen) VALUES(?,?,?,?,?)",
                              (row[0], row[1], digest(token), now, now))
        return {"token": token, "id": cur.lastrowid, "name": row[0], "role": row[1]}

    # --- вход наоборот: устройство показывает QR, владелец сканирует его телефоном ---------------------
    def _clean_pairs(self) -> None:
        now = self._clock()
        for code in [c for c, p in self._pairs.items() if p["expires"] < now]:
            del self._pairs[code]

    def pair_start(self, name: str) -> dict:
        """Устройство без клавиатуры и камеры (телевизор) просит вход: короткий код для QR и секрет, по которому
        оно потом заберёт свой токен. Секрет остаётся на устройстве, код — на экране."""
        self._clean_pairs()
        if len(self._pairs) >= MAX_PAIRS:
            raise AccessError("слишком много устройств ждут подтверждения — попробуйте через пару минут")
        name = " ".join(str(name).split())[:40] or "Устройство"
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        secret = secrets.token_urlsafe(24)
        self._pairs[code] = {"secret": digest(secret), "name": name, "expires": self._clock() + PAIR_TTL, "made": None}
        return {"code": f"{code[:4]}-{code[4:]}", "secret": secret, "expires": self._clock() + PAIR_TTL}

    def pair_info(self, code: str) -> dict:
        self._clean_pairs()
        p = self._pairs.get(normalize(code))
        if p is None:
            raise AccessError("такого кода нет или он устарел — на устройстве появится новый QR")
        return {"name": p["name"], "expires": p["expires"], "approved": p["made"] is not None}

    def pair_approve(self, code: str, name: str, role: str) -> dict:
        """Владелец подтвердил: выдаём устройству свой токен, оно заберёт его при следующем опросе."""
        if role not in ROLES:
            raise AccessError(f"роль: {' или '.join(ROLES)}")
        self._clean_pairs()
        p = self._pairs.get(normalize(code))
        if p is None:
            raise AccessError("такого кода нет или он устарел — на устройстве появится новый QR")
        if p["made"] is not None:
            raise AccessError("это устройство уже подключено")
        name = " ".join(str(name).split())[:40] or p["name"]
        token = secrets.token_urlsafe(32)
        now = self._clock()
        cur = self.db.execute("INSERT INTO access_users(name, role, token_hash, created, last_seen) VALUES(?,?,?,?,?)",
                              (name, role, digest(token), now, now))
        p["made"] = {"token": token, "id": cur.lastrowid, "name": name, "role": role}
        p["expires"] = max(p["expires"], now + 60)       # минута, чтобы устройство успело забрать
        return {"id": cur.lastrowid, "name": name, "role": role}

    def pair_poll(self, secret: str) -> dict:
        """Устройство спрашивает, подтвердили ли его. Токен отдаётся один раз — дальше запрос забыт."""
        self._clean_pairs()
        want = digest(str(secret))
        for code, p in self._pairs.items():
            if hmac.compare_digest(p["secret"], want):
                if p["made"] is None:
                    return {"state": "pending"}
                del self._pairs[code]
                return {"state": "approved", **p["made"]}
        return {"state": "expired"}

    def authenticate(self, token: str) -> dict | None:
        """Чей это токен: {"id", "name", "role"} или None. Отозванный токен не подходит."""
        if not token:
            return None
        row = self.db.execute("SELECT id, name, role, last_seen, token_hash FROM access_users WHERE token_hash = ? "
                              "AND revoked = 0", (digest(token),)).fetchone()
        if row is None or not hmac.compare_digest(row[4], digest(token)):
            return None
        now = self._clock()
        if now - row[3] > SEEN_EVERY:
            self.db.execute("UPDATE access_users SET last_seen = ? WHERE id = ?", (now, row[0]))
        return {"id": row[0], "name": row[1], "role": row[2]}
