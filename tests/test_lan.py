"""Ядро в домашней сети: отвечает только своим сетям и сообщает свой домашний адрес."""
import asyncio

from jarvis import lan


def test_only_own_networks():
    for ok in ("127.0.0.1", "192.168.0.5", "10.1.2.3", "100.69.158.63", "::1", "::ffff:192.168.0.5"):
        assert lan.allowed(ok), ok
    for bad in ("8.8.8.8", "172.17.0.2", "", None, "не адрес"):
        assert not lan.allowed(bad), bad


def test_middleware_blocks_strangers_http_and_ws():
    sent, called = [], []

    async def app(scope, receive, send):
        called.append(scope["type"])

    mw = lan.OnlyHome(app)

    async def send(msg):
        sent.append(msg)

    asyncio.run(mw({"type": "http", "client": ("8.8.8.8", 1)}, None, send))
    asyncio.run(mw({"type": "websocket", "client": ("8.8.8.8", 1)}, None, send))
    asyncio.run(mw({"type": "http", "client": ("192.168.0.5", 1)}, None, send))
    assert sent[0]["status"] == 403 and sent[-1] == {"type": "websocket.close", "code": 1008} and called == ["http"]
    asyncio.run(mw({"type": "lifespan"}, None, send))
    assert called == ["http", "lifespan"]
