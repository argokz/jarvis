"""Уведомления вне текущего канала: Telegram и push через ntfy (работает на Android без GMS)."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque

import httpx

log = logging.getLogger("jarvis.notify")


class AppInbox:
    """Уведомления для приложения Jarvis на телефоне и планшете: оно держит долгий опрос и показывает их
    системными уведомлениями Android. Хранится только последняя сотня, в памяти."""

    def __init__(self, keep: int = 100, clock=time.time):
        self.items: deque[dict] = deque(maxlen=keep)
        self.last = 0
        self._clock = clock
        self._changed = asyncio.Event()

    def add(self, title: str, text: str, priority: int = 3, kind: str = "info") -> dict:
        self.last += 1
        item = {"id": self.last, "ts": self._clock(), "title": title[:80], "text": text[:1500],
                "priority": priority, "kind": kind}
        self.items.append(item)
        self._changed.set()
        self._changed = asyncio.Event()
        return item

    def since(self, after: int) -> list[dict]:
        return [i for i in self.items if i["id"] > after]

    async def wait(self, after: int, timeout: float) -> list[dict]:
        """Новые уведомления после after; нет — ждать до timeout. after < 0 — только узнать, с какого id начинать."""
        if after < 0 or after > self.last:          # первый запрос или ядро перезапускалось — старое не повторяем
            return []
        if (got := self.since(after)):
            return got
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._changed.wait(), timeout)
        return self.since(after)


class Notifier:
    def __init__(self, ntfy_url: str = "", ntfy_topic: str = "", ntfy_token: str = "",
                 client: httpx.AsyncClient | None = None):
        self._bot = None
        self._chats: list[int] = []
        self.ntfy_url, self.ntfy_topic, self.ntfy_token = ntfy_url.rstrip("/"), ntfy_topic, ntfy_token
        self._http = client
        self.focus_mode = lambda: False  # в режиме «работаю» обычные push на телефон не шлются (только срочные priority>=5)
        self.app = AppInbox()            # системные уведомления приложения Jarvis на Android (долгий опрос)

    def use_telegram(self, bot, chat_ids) -> None:
        self._bot, self._chats = bot, list(chat_ids)

    @property
    def telegram(self) -> bool:
        return bool(self._bot and self._chats)

    @property
    def ntfy(self) -> bool:
        return bool(self.ntfy_url and self.ntfy_topic)

    @property
    def available(self) -> bool:
        return self.telegram or self.ntfy

    def where(self) -> str:
        names = [n for n, on in (("Telegram", self.telegram), ("push", self.ntfy)) if on]
        return " и ".join(names)

    async def send(self, text: str, title: str = "Jarvis", priority: int = 3, private: bool = True) -> None:
        """private — в тексте может быть личное (ответ агента, планы на день): в push уходит только заголовок.

        Сервер ntfy часто чужой (ntfy.sh), а тема — просто имя: полный ответ там читал бы кто угодно.
        Telegram получает текст целиком. private=False — служебное: «ядро не отвечает», «зовут».
        """
        if not self.available:
            log.info("уведомление некуда отправить: %s", text[:200])
        await self._telegram(text)
        if priority < 5 and self.focus_mode():
            return
        self.app.add(title, text, priority)            # свои устройства — текст целиком
        if private:
            where = "в Telegram" if self.telegram else "в приложении Jarvis"
            await self._push(f"Подробности — {where}.", title, priority, ["robot"])
        else:
            await self._push(text, title, priority, ["robot"])

    async def confirm(self, confirm_id: str, title: str, details: str, buttons: bool = True) -> None:
        """Telegram — с кнопками. В push только напоминание: секретов и ссылок на действие в нём нет.

        buttons=False — ответить можно только в приложении: в Telegram уходит просто текст.
        """
        markup = None
        if self.telegram and buttons:
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

            markup = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ Да", callback_data=f"cf:{confirm_id}:y"),
                InlineKeyboardButton(text="❌ Нет", callback_data=f"cf:{confirm_id}:n"),
            ]])
        body = f"Нужно подтверждение: {title}" + (f"\n\n{details[:1500]}" if details else "")
        if not buttons:
            body += "\n\nОтвет — в приложении Jarvis."
        await self._telegram(body, markup)
        self.app.add("Нужно подтверждение", title + (f"\n{details[:300]}" if details else ""), 5, "confirm")
        hint = "Откройте приложение или Telegram, чтобы ответить." if buttons else "Ответ — в приложении Jarvis."
        await self._push(f"{title}\n{hint}", "Нужно подтверждение", 5, ["warning"])

    async def alert(self, item_id: int, text: str, priority: int = 4, stop: bool = False) -> None:
        """Сработал таймер, напоминание или будильник. В Telegram — кнопки «стоп» и «отложить»."""
        markup = None
        if self.telegram:
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

            row = [InlineKeyboardButton(text="⏰ Через 10 минут", callback_data=f"al:{item_id}:z")]
            if stop:
                row.insert(0, InlineKeyboardButton(text="⏹ Стоп", callback_data=f"al:{item_id}:s"))
            markup = InlineKeyboardMarkup(inline_keyboard=[row])
        await self._telegram("🔔 " + text, markup)
        self.app.add("🔔 Jarvis", text, priority, "alarm")
        await self._push(text, "Jarvis", priority, ["alarm_clock"])

    async def send_photos(self, photos: list[tuple[bytes, str]]) -> int:
        """Кадры (JPEG, подпись) — в Telegram владельцу. Вернёт, сколько ушло."""
        if not self.telegram or not photos:
            return 0
        from aiogram.types import BufferedInputFile

        sent = 0
        for chat in self._chats:
            for i, (jpg, caption) in enumerate(photos[:10]):
                try:
                    await self._bot.send_photo(chat, BufferedInputFile(jpg, f"jarvis-{i}.jpg"), caption=caption[:1000])
                    sent += 1
                except Exception:
                    log.exception("не удалось отправить фото в Telegram")
        return sent

    async def _telegram(self, text: str, markup=None) -> None:
        if not self.telegram:
            return
        for chat in self._chats:
            try:
                parts = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
                for i, part in enumerate(parts):
                    last = i == len(parts) - 1
                    await self._bot.send_message(chat, part, reply_markup=markup if last else None)
            except Exception:
                log.exception("не удалось отправить в Telegram")

    async def _push(self, text: str, title: str, priority: int, tags: list[str]) -> None:
        if not self.ntfy:
            return
        headers = {"Authorization": f"Bearer {self.ntfy_token}"} if self.ntfy_token else {}
        payload = {"topic": self.ntfy_topic, "message": text[:3500], "title": title,
                   "priority": priority, "tags": tags}
        try:
            client = self._http or httpx.AsyncClient(timeout=10)
            try:
                r = await client.post(self.ntfy_url, json=payload, headers=headers)
                if r.status_code >= 300:
                    log.error("ntfy вернул %s: %s", r.status_code, r.text[:200])
            finally:
                if self._http is None:
                    await client.aclose()
        except httpx.HTTPError as e:
            log.error("ntfy недоступен: %r", e)
