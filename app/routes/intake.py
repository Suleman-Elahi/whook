"""Unauthenticated webhook intake. Included LAST so it never shadows app routes.

Behavior:
- Unknown path -> 404.
- Paused webhook -> 200 with {"status": "paused"} (explicit, sender-friendly); nothing queued.
- Body over MAX_BODY_BYTES -> 413.
- Per-webhook rate limit exceeded -> 429 with Retry-After.
- Redis/enqueue failure -> 503 (so senders retry) instead of silently losing the payload.
"""
from __future__ import annotations

from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import JSONResponse
from rq.exceptions import NoSuchJobError

from app.core import SessionLocal, queue, redis_conn
from app.core.config import settings
from app.models import Webhook
from app.utils.security import RateLimiter

router = APIRouter()

limiter = RateLimiter(redis_conn, settings.RATE_LIMIT_PER_MINUTE)

ALLOWED_INTAKE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@router.api_route("/{path:path}", methods=["POST", "PUT", "PATCH", "DELETE"])
async def handle_webhook(path: str, request: Request):
    db = SessionLocal()
    try:
        webhook = db.query(Webhook).filter(Webhook.url == path).first()
    finally:
        db.close()
    if not webhook:
        raise HTTPException(status_code=404, detail="Webhook not found")

    if not webhook.status:
        return JSONResponse(
            {"message": "Webhook is paused", "status": "paused"}, status_code=200
        )

    if request.headers.get("content-length"):
        try:
            if int(request.headers["content-length"]) > settings.MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail="Request body too large")
        except ValueError:
            pass

    allowed, retry_after = limiter.check(f"webhook:{webhook.id}")
    if not allowed:
        return JSONResponse(
            {"message": "Rate limit exceeded", "status": "rate_limited"},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    try:
        headers = {k: v for k, v in request.headers.items()}
        query_params = dict(request.query_params)
        body = await request.body()
        if len(body) > settings.MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Request body too large")
        # Cap each header value to avoid a single giant header blowing up Redis/TEXT.
        headers = {k: (v[:8000] if isinstance(v, str) else v) for k, v in headers.items()}
        body_text = body.decode("utf-8", errors="replace") if body else ""

        job = queue.enqueue(
            "worker.process_webhook_in_background",
            webhook.id,
            headers,
            body_text,
            query_params,
            request.method,
            # Leave room for per-destination retries with backoff (see worker.py).
            job_timeout=400,
            result_ttl=3600,
            failure_ttl=86400,
        )

        return JSONResponse(
            {
                "message": "Webhook received and queued for processing",
                "job_id": job.id,
                "status": "queued",
            },
            status_code=202,
        )
    except HTTPException:
        raise
    except Exception:
        # 503 (not 500): the payload was NOT accepted, so well-behaved senders retry.
        raise HTTPException(status_code=503, detail="Failed to queue webhook, please retry")
