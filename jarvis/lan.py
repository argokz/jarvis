"""Ядро в домашней сети: телефон, планшет и ТВ дома ходят к нему напрямую, а не через ретранслятор
Tailscale (там каждый обмен ~0,2 с, по Wi-Fi — миллисекунды). Вне дома — по-прежнему через Tailscale.

Ядро слушает все адреса, но отвечает только своим: этому компьютеру, домашней сети (192.168.x.x, 10.x)
и Tailscale (100.64.0.0/10). Остальным — 403 ещё до проверки токена.
"""
from __future__ import annotations

import ipaddress
import socket

ALLOWED = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "::1/128", "192.168.0.0/16", "10.0.0.0/8", "100.64.0.0/10", "fd7a:115c:a1e0::/48")]
PORT = 8010


def allowed(host: str | None) -> bool:
    if not host:
        return False
    if host == "testclient":          # TestClient в тестах
        return True
    try:
        ip = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in ALLOWED)


def local_ip() -> str:
    """Адрес этого компьютера в домашней сети (по маршруту к роутеру; пакеты не отправляются)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.168.0.1", 9))
            ip = s.getsockname()[0]
        except OSError:
            return ""
    return ip if ipaddress.ip_address(ip).is_private and not ip.startswith("172.") else ""


def lan_url(port: int = PORT) -> str:
    ip = local_ip()
    return f"http://{ip}:{port}" if ip else ""


class OnlyHome:
    """ASGI-прослойка: HTTP и WebSocket только из своих сетей."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and not allowed((scope.get("client") or (None,))[0]):
            if scope["type"] == "http":
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
                await send({"type": "http.response.body", "body": "чужая сеть".encode()})
            else:
                await send({"type": "websocket.close", "code": 1008})
            return
        await self.app(scope, receive, send)
