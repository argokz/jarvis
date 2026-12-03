"""Переговорное устройство между своими устройствами: говорить на ПК или планшет и слышать, что отвечают.

Приложения владельца держат WebSocket /intercom/ws: {type: hello, id, name}. Звонок {type: call, to} — своё же
устройство принимает сам (плашка «разговор» с «Завершить»). Звук — PCM16 16 кГц моно двоичными сообщениями:
ядро пересылает их второй стороне разговора, ничего не записывая. {type: hangup} — конец.
"""
from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field


@dataclass
class Peer:
    id: str
    name: str
    send_text: object            # async fn(str)
    send_bytes: object           # async fn(bytes)
    with_whom: str = ""
    sessions: int = field(default=1)


class Intercom:
    def __init__(self):
        self.peers: dict[str, Peer] = {}

    def listing(self, me: str = "") -> list[dict]:
        return [{"id": p.id, "name": p.name, "busy": bool(p.with_whom)} for p in self.peers.values() if p.id != me]

    async def _tell(self, peer: Peer | None, msg: dict) -> None:
        if peer:
            with contextlib.suppress(Exception):
                await peer.send_text(json.dumps(msg, ensure_ascii=False))

    async def _roster(self) -> None:
        for p in list(self.peers.values()):
            await self._tell(p, {"type": "peers", "peers": self.listing(p.id)})

    async def join(self, pid: str, name: str, send_text, send_bytes) -> Peer:
        old = self.peers.get(pid)
        if old and old.with_whom:                   # то же устройство переподключилось — разговор обрываем честно
            await self.hangup(pid)
        peer = Peer(pid, (name or "Устройство")[:40], send_text, send_bytes)
        self.peers[pid] = peer
        await self._roster()
        return peer

    async def leave(self, peer: Peer) -> None:
        if self.peers.get(peer.id) is not peer:
            return
        if peer.with_whom:
            await self.hangup(peer.id)
        del self.peers[peer.id]
        await self._roster()

    async def call(self, src: str, dst: str) -> str:
        a, b = self.peers.get(src), self.peers.get(dst)
        if not a or not b or src == dst:
            return "устройство не в сети — откройте на нём приложение"
        if b.with_whom or a.with_whom:
            return "уже идёт разговор"
        a.with_whom, b.with_whom = dst, src
        await self._tell(b, {"type": "incoming", "from": src, "name": a.name})
        await self._tell(a, {"type": "connected", "with": dst, "name": b.name})
        await self._roster()
        return ""

    async def hangup(self, pid: str) -> None:
        a = self.peers.get(pid)
        if not a or not a.with_whom:
            return
        b = self.peers.get(a.with_whom)
        a.with_whom = ""
        if b:
            b.with_whom = ""
            await self._tell(b, {"type": "ended", "by": a.name})
        await self._tell(a, {"type": "ended", "by": a.name})
        await self._roster()

    async def audio(self, pid: str, chunk: bytes) -> None:
        """Кусок звука — второй стороне разговора (не больше ~0.5 с за раз)."""
        a = self.peers.get(pid)
        if a and a.with_whom and 0 < len(chunk) <= 32000:
            b = self.peers.get(a.with_whom)
            if b:
                with contextlib.suppress(Exception):
                    await b.send_bytes(chunk)
