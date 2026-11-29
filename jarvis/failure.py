"""Сообщить, что служба Jarvis упала и systemd перестал её поднимать.

Ядро о своей смерти сообщить не может, поэтому это делает systemd: в jarvis-core.service стоит
`OnFailure=jarvis-failure@%n.service`, а та служба запускает `python -m jarvis.failure <служба>`.
Срабатывает, когда перезапуски не помогли (служба в состоянии failed), а не при каждом падении.

Сообщение — в Telegram и push теми же настройками, что у ядра (.env и data/settings.json). Журнала в
нём нет: push часто идёт через чужой сервер, а в журнале бывает личное.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import sys

import httpx

from .notify import Notifier

log = logging.getLogger("jarvis.failure")

NAMES = {"jarvis-core.service": "Ядро Jarvis", "jarvis-voice.service": "Голосовой клиент Jarvis",
         "jarvis-stt.service": "Распознавание речи", "jarvis-tts.service": "Синтез речи"}


def message(unit: str, host: str = "") -> str:
    name = NAMES.get(unit, unit)
    where = f" на {host}" if host else ""
    return (f"⚠️ {name}{where} остановилось и не поднимается: systemd перестал его перезапускать. "
            f"Посмотреть причину: journalctl --user -u {unit} -n 50; запустить снова: "
            f"systemctl --user restart {unit}")


class TelegramHttp:
    """Минимальный бот для одного сообщения: без long polling и без библиотеки ядра."""

    def __init__(self, token: str, client: httpx.AsyncClient):
        self.token, self.client = token, client

    async def send_message(self, chat, text, reply_markup=None):
        r = await self.client.post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                                   json={"chat_id": chat, "text": text})
        r.raise_for_status()


async def notify(unit: str, settings, client: httpx.AsyncClient | None = None) -> bool:
    """Отправить сообщение. False — отправлять некуда (ни Telegram, ни push не настроены)."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=10)
    try:
        n = Notifier(settings.ntfy_url, settings.ntfy_topic, settings.ntfy_token, client=client)
        if settings.telegram_token and settings.telegram_allowed:
            n.use_telegram(TelegramHttp(settings.telegram_token, client), sorted(settings.telegram_allowed))
        if not n.available:
            return False
        await n.send(message(unit, socket.gethostname()), title="Jarvis: служба упала", priority=5, private=False)
        return True
    finally:
        if own:
            await client.aclose()


def targets(settings) -> list[str]:
    out = []
    if settings.telegram_token and settings.telegram_allowed:
        out.append(f"Telegram ({len(settings.telegram_allowed)} чат.)")
    if settings.ntfy_url and settings.ntfy_topic:
        out.append("push")
    return out


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = [a for a in argv[1:] if a != "--dry-run"]
    unit = args[0] if args else "jarvis-core.service"
    from .config import Settings  # .env и data/settings.json читаются здесь, как у ядра
    settings = Settings()
    if "--dry-run" in argv:  # проверка установки: куда ушло бы сообщение, без отправки
        print(message(unit, socket.gethostname()))
        print("Куда:", ", ".join(targets(settings)) or "некуда — Telegram и push не настроены")
        return 0
    if not asyncio.run(notify(unit, settings)):
        log.warning("Telegram и push не настроены — сообщить о падении %s некуда", unit)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
