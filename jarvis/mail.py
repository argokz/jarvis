"""Почта только на чтение (IMAP SSL): проверка непрочитанных писем, поиск и строка для утреннего брифинга.

Работает строго в режиме `readonly=True`: письма никогда не помечаются прочитанными, не удаляются и не отправляются.
"""
from __future__ import annotations

import asyncio
import contextlib
import email
from email.header import decode_header
from email.message import Message
import html
import imaplib
import re
from typing import Any

TIMEOUT = 8.0

TOOL = {
    "name": "mail_check",
    "description": (
        "Проверить почту (только чтение, письма не помечаются прочитанными). "
        "action: unread — последние непрочитанные письма; search — поиск писем по теме или отправителю query. "
        "limit — сколько писем показать (по умолчанию 5, до 10)."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["unread", "search"]},
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["action"],
    },
}


class MailError(Exception):
    pass


def decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, enc in decode_header(raw):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(enc or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return " ".join("".join(parts).split())


def extract_snippet(msg: Message, limit: int = 160) -> str:
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            ctype = part.get_content_type()
            if ctype == "text/plain":
                payload = part.get_payload(decode=True)
                if payload:
                    body = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                    break
        if not body:
            for part in msg.walk():
                if part.get_content_type() == "text/html":
                    payload = part.get_payload(decode=True)
                    if payload:
                        raw = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                        body = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.I | re.S)))
                        break
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            raw = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
            if msg.get_content_type() == "text/html":
                raw = html.unescape(re.sub(r"<[^>]+>", " ", raw))
            body = raw
    clean = " ".join(body.split())
    return clean[:limit] + ("…" if len(clean) > limit else "")


def parse_message(raw_bytes: bytes) -> dict:
    msg = email.message_from_bytes(raw_bytes)
    sender = decode_mime_header(msg.get("From"))
    subject = decode_mime_header(msg.get("Subject")) or "(без темы)"
    date = decode_mime_header(msg.get("Date"))
    snippet = extract_snippet(msg)
    return {"from": sender, "subject": subject, "date": date, "snippet": snippet}


class Mail:
    def __init__(self, host: str = "", user: str = "", password: str = "", port: int = 993,
                 folder: str = "INBOX", connector: Any = None):
        self.host = host.strip()
        self.user = user.strip()
        self.password = password.strip()
        self.port = int(port or 993)
        self.folder = folder.strip() or "INBOX"
        self._connector = connector  # для тестов (подмена imaplib.IMAP4_SSL)

    @property
    def enabled(self) -> bool:
        return bool(self.host and self.user and self.password)

    def _fetch_sync(self, criteria: str, limit: int = 5) -> tuple[int, list[dict]]:
        if not self.enabled:
            raise MailError("почта не настроена (задайте JARVIS_IMAP_HOST, JARVIS_IMAP_USER и JARVIS_IMAP_PASSWORD)")
        conn = None
        try:
            if self._connector is not None:
                conn = self._connector(self.host, self.port, timeout=TIMEOUT)
            else:
                conn = imaplib.IMAP4_SSL(self.host, self.port, timeout=TIMEOUT)
            conn.login(self.user, self.password)
            typ, _ = conn.select(self.folder, readonly=True)
            if typ != "OK":
                raise MailError(f"не удалось открыть папку {self.folder}")
            typ, data = conn.search(None, criteria)
            if typ != "OK":
                return 0, []
            ids = (data[0] or b"").split()
            total = len(ids)
            out: list[dict] = []
            for num in reversed(ids[-max(1, min(limit, 10)):]):
                ftyp, fdata = conn.fetch(num, "(BODY.PEEK[])")
                if ftyp != "OK" or not fdata:
                    continue
                raw = next((item[1] for item in fdata if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], (bytes, bytearray))), b"")
                if raw:
                    out.append(parse_message(bytes(raw)))
            return total, out
        except MailError:
            raise
        except Exception as e:
            raise MailError(f"ошибка IMAP: {e}") from e
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.logout()

    async def unread(self, limit: int = 5) -> tuple[int, list[dict]]:
        return await asyncio.to_thread(self._fetch_sync, "UNSEEN", limit)

    async def search(self, query: str, limit: int = 5) -> list[dict]:
        q = query.strip().lower()
        _, recent = await asyncio.to_thread(self._fetch_sync, "ALL", 30)
        if not q:
            return recent[:limit]
        matched = [
            m for m in recent
            if q in m["from"].lower() or q in m["subject"].lower() or q in m["snippet"].lower()
        ]
        return matched[:limit]

    async def brief_unread(self) -> str:
        """Короткая строка для утреннего брифинга (пусто, если непрочитанных нет)."""
        if not self.enabled:
            return ""
        total, items = await self.unread(limit=3)
        if total == 0:
            return ""
        heads = "; ".join(f"{m['subject']} (от {m['from'].split('<')[0].strip() or m['from']})" for m in items[:2])
        return f"Непрочитанных писем: {total}" + (f" — {heads}." if heads else ".")

    async def call(self, args: dict) -> str:
        action = str(args.get("action") or "unread").strip().lower()
        limit = int(args.get("limit") or 5)
        if action == "unread":
            total, items = await self.unread(limit)
            if not items:
                return "Непрочитанных писем нет."
            lines = [f"- {m['from']}: «{m['subject']}» — {m['snippet']}" for m in items]
            return f"Непрочитанных писем: {total} (показаны последние {len(items)}):\n" + "\n".join(lines)
        if action == "search":
            q = str(args.get("query") or "")
            items = await self.search(q, limit)
            if not items:
                return f"Писем по запросу «{q}» среди последних 30 не найдено."
            lines = [f"- {m['from']}: «{m['subject']}» — {m['snippet']}" for m in items]
            return f"Найденные письма ({len(items)}):\n" + "\n".join(lines)
        raise MailError("mail_check: action должен быть unread или search")
