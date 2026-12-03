"""Trust X-Forwarded-* from the local reverse proxy.

Works on any Starlette version (no dependency on ProxyHeadersMiddleware).
Only honors the headers when the direct peer is a trusted private/loopback IP.
"""
from __future__ import annotations

import ipaddress


def _is_trusted_host(host: str | None, trusted: tuple) -> bool:
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    return any(ip in net for net in trusted)


class ProxyHeadersMiddleware:
    def __init__(self, app, trusted_hosts=("127.0.0.1", "localhost", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        self.app = app
        self.trusted = []
        for h in trusted_hosts:
            try:
                self.trusted.append(ipaddress.ip_network(h, strict=False))
            except ValueError:
                pass

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            client = scope.get("client")
            peer = client[0] if client else None
            if _is_trusted_host(peer, self.trusted):
                headers = dict(scope.get("headers", []))
                proto = headers.get(b"x-forwarded-proto", b"").decode().split(",")[0].strip()
                host = headers.get(b"x-forwarded-host", b"").decode().split(",")[0].strip() or \
                    headers.get(b"host", b"").decode().split(",")[0].strip()
                if proto in ("http", "https"):
                    scope["scheme"] = proto
                if host:
                    headers[b"host"] = host.encode()
                    scope["headers"] = list(headers.items())
                    # Starlette's request.base_url uses server+schema; keep server host in sync
                    # when no explicit port is given.
                    server = scope.get("server")
                    if server:
                        port = 443 if scope["scheme"] == "https" else 80
                        scope["server"] = (host.split(":")[0], port)
        await self.app(scope, receive, send)
