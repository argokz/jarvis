"""Подтверждения опасных действий: вопрос уходит во все каналы, ответ — из любого."""
from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from .events import EventBus
from .notify import Notifier
from .store import Store


@dataclass
class Pending:
    id: str
    title: str
    details: str
    channel: str
    created: float
    expires: float
    future: asyncio.Future = field(repr=False)
    link: dict | None = None                 # к чему относится вопрос, например {"run": id}
    approvers: frozenset[str] | None = None  # кто вправе ответить; None — любой канал

    def public(self) -> dict:
        out = {"id": self.id, "title": self.title, "details": self.details, "channel": self.channel,
               "created": self.created, "expires": self.expires}
        if self.link:
            out["link"] = self.link
        if self.approvers:
            out["approvers"] = sorted(self.approvers)
        return out

    def allows(self, by: str) -> bool:
        return not self.approvers or by in self.approvers


class Confirmations:
    def __init__(self, bus: EventBus, notifier: Notifier, store: Store, user_id: str = "owner"):
        self.bus, self.notifier, self.store, self.user = bus, notifier, store, user_id
        self.items: dict[str, Pending] = {}

    def pending(self) -> list[dict]:
        return [p.public() for p in self.items.values()]

    def get(self, confirm_id: str) -> Pending | None:
        return self.items.get(confirm_id)

    async def ask(self, title: str, details: str = "", timeout: float = 300.0, channel: str = "", *,
                  link: dict | None = None, approvers: Iterable[str] | None = None,
                  on_created: Callable[[str], None] | None = None) -> bool:
        """Ждёт решения пользователя. Нет ответа за timeout — значит «нет».

        approvers ограничивает, откуда можно ответить; on_created получает id сразу после регистрации.
        """
        now = time.time()
        item = Pending(secrets.token_urlsafe(8), title, details[:2000], channel, now, now + timeout,
                       asyncio.get_running_loop().create_future(), link or None,
                       frozenset(approvers) if approvers else None)
        self.items[item.id] = item
        try:
            if on_created:
                on_created(item.id)
            self.store.log(self.user, channel, "confirm_asked", title, {"id": item.id, "details": item.details})
            self.bus.publish({"type": "confirm", **item.public()})
            await self._notify(item)
            return await asyncio.wait_for(asyncio.shield(item.future), timeout)
        except TimeoutError:
            self._close(item, False, "timeout")
            return False
        except asyncio.CancelledError:
            self._close(item, False, "cancelled")
            raise
        finally:
            self.items.pop(item.id, None)

    async def _notify(self, item: Pending) -> None:
        """Кнопки в Telegram — только если оттуда можно ответить; иначе просто весть."""
        with contextlib.suppress(Exception):
            if item.allows("telegram"):
                await self.notifier.confirm(item.id, item.title, item.details)
            else:
                await self.notifier.confirm(item.id, item.title, item.details, buttons=False)

    def resolve(self, confirm_id: str, approved: bool, by: str) -> bool:
        """Ответ из канала, которому отвечать нельзя, отклоняется: вопрос остаётся открытым."""
        item = self.items.get(confirm_id)
        if item is None or item.future.done() or not item.allows(by):
            return False
        item.future.set_result(approved)
        self._close(item, approved, by)
        return True

    def _close(self, item: Pending, approved: bool, by: str) -> None:
        self.store.log(self.user, by, "confirm_resolved", item.title, {"id": item.id, "approved": approved})
        self.bus.publish({"type": "confirm_resolved", "id": item.id, "approved": approved, "by": by})
