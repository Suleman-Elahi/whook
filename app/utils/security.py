"""Shared security helpers: CSRF, JSON content-type enforcement, SSRF-safe URL checks."""
from __future__ import annotations

import ipaddress
import secrets
import socket
import time
from urllib.parse import urlparse

from fastapi import HTTPException, Request

SENSITIVE_HEADERS = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
}

# Blocked at validation time: loopback / private / link-local / reserved,
# plus cloud metadata endpoints that SSRF classically targets.
_METADATA_IPS = {"169.254.169.254", "fd00:ec2::254", "100.100.100.200"}


def get_csrf_token(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return token


def validate_csrf(request: Request, form_data) -> None:
    expected = request.session.get("csrf_token")
    provided = form_data.get("csrf_token", "")
    if not expected or not provided or not secrets.compare_digest(str(provided), str(expected)):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")


def require_json(request: Request) -> None:
    """Reject non-JSON POSTs to JSON APIs (also a CSRF mitigation)."""
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != "application/json":
        raise HTTPException(status_code=415, detail="Content-Type must be application/json")


def _host_resolves_to_blocked(hostname: str) -> str | None:
    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        return f"Could not resolve host: {hostname}"
    for info in infos:
        ip_str = info[4][0]
        if ip_str in _METADATA_IPS:
            return f"Destination resolves to blocked metadata address: {ip_str}"
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return f"Destination resolves to invalid address: {ip_str}"
        if (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return f"Destination resolves to non-public address: {ip_str}"
    return None


def validate_destination_url(url: str) -> str:
    """Validate a forwarding destination. Returns the normalized URL or raises 400."""
    url = (url or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="Empty destination URL")
    if len(url) > 2000:
        raise HTTPException(status_code=400, detail="Destination URL too long")
    try:
        parsed = urlparse(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid destination URL: {e}")
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="Destination URL must use http or https")
    if not parsed.hostname:
        raise HTTPException(status_code=400, detail="Destination URL must have a host")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="Destination URL must not embed credentials")
    blocked = _host_resolves_to_blocked(parsed.hostname)
    if blocked:
        raise HTTPException(status_code=400, detail=f"Destination not allowed: {blocked}")
    return url


def strip_sensitive_headers(headers: dict) -> dict:
    return {k: v for k, v in headers.items() if k.lower() not in SENSITIVE_HEADERS}


class RateLimiter:
    """Tiny Redis-backed sliding-window rate limiter (per webhook)."""

    def __init__(self, redis_conn, limit_per_minute: int):
        self.redis = redis_conn
        self.limit = limit_per_minute

    def check(self, key: str) -> tuple[bool, int]:
        """Returns (allowed, retry_after_seconds). Never blocks intake on Redis errors."""
        now = int(time.time())
        window = now // 60
        redis_key = f"ratelimit:{key}:{window}"
        try:
            count = self.redis.incr(redis_key)
            if count == 1:
                self.redis.expire(redis_key, 70)
            if count > self.limit:
                return False, 60 - (now % 60)
            return True, 0
        except Exception:
            return True, 0
