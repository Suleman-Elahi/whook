"""Dashboard + webhook management routes (all require authentication).

NOTE: the unauthenticated intake endpoint (POST /{path}) lives in
app/routes/intake.py, which is included LAST so it can never shadow these routes.
"""
from __future__ import annotations

import asyncio
import json
import random
import string
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from RestrictedPython import compile_restricted
from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from app.core import SessionLocal
from app.core.config import settings
from app.core.database import get_db
from app.models import Webhook, WebhookRequest, Destination
from app.utils.auth import get_current_user, require_auth
from app.utils.security import (
    get_csrf_token,
    require_json,
    validate_csrf,
    validate_destination_url,
)

router = APIRouter()
templates = Jinja2Templates(directory="templates")

ALLOWED_METHODS_BADGE = {"POST", "PUT", "PATCH", "GET", "DELETE"}


def _public_base_url(request: Request) -> str:
    if settings.PUBLIC_BASE_URL:
        return settings.PUBLIC_BASE_URL
    return str(request.base_url).rstrip("/")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso_z(dt: datetime | None) -> str | None:
    if not dt:
        return None
    if dt.tzinfo is None:
        return dt.isoformat() + "Z"
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _load_dashboard(user_id: int, q: str = "") -> dict:
    """Sync loader run in a thread: one aggregate query, no N+1, plain dicts out."""
    db = SessionLocal()
    try:
        wq = db.query(Webhook).filter(Webhook.user_id == user_id)
        if q:
            like = f"%{q}%"
            wq = wq.filter((Webhook.name.ilike(like)) | (Webhook.url.ilike(like)))
        webhooks = wq.order_by(Webhook.id.desc()).limit(500).all()
        ids = [w.id for w in webhooks]

        stats: dict[int, dict] = {}
        if ids:
            rows = (
                db.query(
                    WebhookRequest.webhook_id,
                    func.count(WebhookRequest.id),
                    func.sum(case((WebhookRequest.forward_ok.is_(True), 1), else_=0)),
                    func.max(WebhookRequest.timestamp),
                )
                .filter(WebhookRequest.webhook_id.in_(ids))
                .group_by(WebhookRequest.webhook_id)
                .all()
            )
            for wid, total, ok, last in rows:
                stats[wid] = {"total": total, "ok": int(ok or 0), "last": last}

        cutoff = _utcnow() - timedelta(hours=24)
        total_24h = (
            db.query(func.count(WebhookRequest.id))
            .join(Webhook, Webhook.id == WebhookRequest.webhook_id)
            .filter(Webhook.user_id == user_id, WebhookRequest.timestamp >= cutoff)
            .scalar()
            or 0
        )

        items = []
        for w in webhooks:
            s = stats.get(w.id, {"total": 0, "ok": 0, "last": None})
            total = s["total"]
            items.append(
                {
                    "id": w.id,
                    "url": w.url,
                    "name": w.name,
                    "status": w.status,
                    "request_count": total,
                    "last_activity": s["last"],
                    "success_rate": (round(s["ok"] / total * 100) if total else None),
                }
            )
        return {"webhooks": items, "total_24h": total_24h}
    finally:
        db.close()


def _load_webhook_detail(user_id: int, path: str) -> dict | None:
    """Sync loader run in a thread. Bodies deferred for the list query."""
    db = SessionLocal()
    try:
        webhook = (
            db.query(Webhook)
            .filter(Webhook.url == path, Webhook.user_id == user_id)
            .first()
        )
        if not webhook:
            return None
        total = (
            db.query(func.count(WebhookRequest.id))
            .filter(WebhookRequest.webhook_id == webhook.id)
            .scalar()
            or 0
        )
        rows = (
            db.query(
                WebhookRequest.id,
                WebhookRequest.timestamp,
                WebhookRequest.method,
                WebhookRequest.status_code,
                WebhookRequest.forward_ok,
                WebhookRequest.response_ms,
                WebhookRequest.transform_error,
                func.length(WebhookRequest.body).label("body_len"),
            )
            .filter(WebhookRequest.webhook_id == webhook.id)
            .order_by(WebhookRequest.timestamp.desc())
            .limit(100)
            .all()
        )
        requests_list = [
            {
                "id": r.id,
                "timestamp": r.timestamp,
                "timestamp_z": _iso_z(r.timestamp),
                "method": r.method or "POST",
                "status_code": r.status_code,
                "forward_ok": r.forward_ok,
                "response_ms": r.response_ms,
                "transform_error": r.transform_error,
                "body_len": r.body_len or 0,
            }
            for r in rows
        ]
        return {
            "webhook": {
                "id": webhook.id,
                "url": webhook.url,
                "name": webhook.name,
                "status": webhook.status,
            },
            "requests": requests_list,
            "total_requests": total,
        }
    finally:
        db.close()


@router.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Home page - requires authentication"""
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login")

    q = request.query_params.get("q", "").strip()[:100]
    try:
        data = await asyncio.to_thread(_load_dashboard, user["id"], q)
    except Exception as e:
        raise HTTPException(status_code=500, detail="Failed to load dashboard")
    return templates.TemplateResponse(
        request,
        "index.html",
        {"webhooks": data["webhooks"], "total_24h": data["total_24h"], "user": user, "q": q},
    )


@router.post("/add_webhook")
async def add_webhook(request: Request):
    user = require_auth(request)
    require_json(request)
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    webhook_name = (data.get("name") or "").strip()
    if not webhook_name:
        raise HTTPException(status_code=400, detail="Webhook name is required")
    if len(webhook_name) > 100:
        raise HTTPException(status_code=400, detail="Webhook name must be 100 characters or less")

    db = SessionLocal()
    try:
        new_webhook = None
        for _ in range(5):
            random_string = "".join(random.choices(string.ascii_letters + string.digits, k=12))
            candidate = Webhook(url=random_string, name=webhook_name, user_id=user["id"])
            db.add(candidate)
            try:
                db.commit()
                db.refresh(candidate)
                new_webhook = candidate
                break
            except IntegrityError:
                db.rollback()
        if new_webhook is None:
            raise HTTPException(status_code=500, detail="Could not generate a unique webhook URL")
        full_url = f"{_public_base_url(request)}/{new_webhook.url}"
        return JSONResponse({"url": full_url, "path": new_webhook.url, "name": webhook_name}, status_code=201)
    finally:
        db.close()


@router.post("/pause")
async def pause_webhook(request: Request):
    """Idempotent status update. Send {"url", "active": bool}; omitting "active" toggles (legacy)."""
    user = require_auth(request)
    require_json(request)
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    webhook_url = data.get("url")
    if not webhook_url:
        raise HTTPException(status_code=400, detail="Missing 'url'")

    db = SessionLocal()
    try:
        webhook = (
            db.query(Webhook)
            .filter(Webhook.url == webhook_url, Webhook.user_id == user["id"])
            .first()
        )
        if not webhook:
            raise HTTPException(status_code=404, detail="Webhook not found")

        if "active" in data:
            webhook.status = bool(data["active"])
        else:
            webhook.status = not webhook.status
        db.commit()
        return JSONResponse(
            {"message": "Webhook status updated successfully", "status": webhook.status},
            status_code=200,
        )
    finally:
        db.close()


@router.post("/delete")
async def delete_webhook(request: Request):
    user = require_auth(request)
    require_json(request)
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    webhook_url = data.get("url")
    if not webhook_url:
        raise HTTPException(status_code=400, detail="Missing 'url'")

    db = SessionLocal()
    try:
        webhook = (
            db.query(Webhook)
            .filter(Webhook.url == webhook_url, Webhook.user_id == user["id"])
            .first()
        )
        if not webhook:
            raise HTTPException(status_code=404, detail="Webhook not found")
        # Requests are deleted via cascade; explicit delete kept for clarity.
        db.query(WebhookRequest).filter(WebhookRequest.webhook_id == webhook.id).delete(
            synchronize_session=False
        )
        db.delete(webhook)
        db.commit()
        return JSONResponse({"message": "Webhook deleted successfully"}, status_code=200)
    finally:
        db.close()


@router.post("/delete_request")
async def delete_webhook_request(request: Request):
    user = require_auth(request)
    require_json(request)
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    try:
        req_id = int(data.get("id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid 'id'")

    db = SessionLocal()
    try:
        webhook_request = db.get(WebhookRequest, req_id)
        if not webhook_request:
            raise HTTPException(status_code=404, detail="Webhook request not found")

        webhook = (
            db.query(Webhook)
            .filter(Webhook.id == webhook_request.webhook_id, Webhook.user_id == user["id"])
            .first()
        )
        if not webhook:
            raise HTTPException(status_code=403, detail="Forbidden")

        db.delete(webhook_request)
        db.commit()
        return JSONResponse({"message": "Webhook request deleted successfully"}, status_code=200)
    finally:
        db.close()


@router.post("/webhooks/delete_all")
async def delete_all_webhooks(request: Request):
    user = require_auth(request)
    require_json(request)
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    webhook_url = data.get("webhook_id")
    if not webhook_url:
        raise HTTPException(status_code=400, detail="Missing 'webhook_id'")

    db = SessionLocal()
    try:
        webhook = (
            db.query(Webhook)
            .filter(Webhook.url == webhook_url, Webhook.user_id == user["id"])
            .first()
        )
        if not webhook:
            raise HTTPException(status_code=404, detail="Webhook not found")

        num_deleted = (
            db.query(WebhookRequest)
            .filter(WebhookRequest.webhook_id == webhook.id)
            .delete(synchronize_session=False)
        )
        db.commit()
        return JSONResponse(
            {"message": f"Successfully deleted {num_deleted} webhook requests."}, status_code=200
        )
    except HTTPException:
        raise
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="An error occurred while deleting requests")
    finally:
        db.close()


def _render_settings(request: Request, user: dict, webhook, destinations: str, error: str | None = None, status: int = 200):
    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "webhook": {"id": webhook.id, "url": webhook.url, "name": webhook.name, "status": webhook.status},
            "destinations": destinations,
            "saved_script": webhook.transformation_script or "",
            "csrf_token": get_csrf_token(request),
            "settings_error": error,
            "user": user,
        },
        status_code=status,
    )


@router.get("/settings/{webhook_id}", response_class=HTMLResponse)
async def webhook_settings_get(webhook_id: str, request: Request):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login")

    db = SessionLocal()
    try:
        webhook = (
            db.query(Webhook)
            .filter(Webhook.url == webhook_id, Webhook.user_id == user["id"])
            .first()
        )
        if not webhook:
            raise HTTPException(status_code=404, detail="Webhook not found")

        destinations = ", ".join([d.url for d in webhook.destinations])
        return _render_settings(request, user, webhook, destinations)
    finally:
        db.close()


@router.post("/settings/{webhook_id}")
async def webhook_settings_post(webhook_id: str, request: Request):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login")

    form_data = await request.form()
    try:
        validate_csrf(request, form_data)
    except HTTPException as e:
        raise HTTPException(status_code=403, detail=e.detail)

    db = SessionLocal()
    try:
        webhook = (
            db.query(Webhook)
            .filter(Webhook.url == webhook_id, Webhook.user_id == user["id"])
            .first()
        )
        if not webhook:
            raise HTTPException(status_code=404, detail="Webhook not found")

        raw_urls = form_data.get("destination_urls", "") or ""
        urls = [u.strip() for u in raw_urls.replace("\n", ",").replace("\r", "").split(",") if u.strip()]
        if len(urls) > settings.MAX_DESTINATIONS:
            return _render_settings(
                request, user, webhook, raw_urls,
                error=f"Too many destinations (max {settings.MAX_DESTINATIONS}).",
                status=400,
            )
        validated: list[str] = []
        for url in urls:
            try:
                validated.append(validate_destination_url(url))
            except HTTPException as e:
                return _render_settings(
                    request, user, webhook, raw_urls,
                    error=f"Invalid destination '{url}': {e.detail}",
                    status=400,
                )

        script = (form_data.get("transformation_script", "") or "").strip() or None
        if script and len(script) > settings.MAX_TRANSFORM_SCRIPT_CHARS:
            return _render_settings(
                request, user, webhook, raw_urls,
                error=f"Transformation script too long (max {settings.MAX_TRANSFORM_SCRIPT_CHARS} chars).",
                status=400,
            )
        if script:
            try:
                compile_restricted(script, "<transform-check>", "exec")
            except SyntaxError as e:
                return _render_settings(
                    request, user, webhook, raw_urls,
                    error=f"Transformation script has a syntax error: {e}",
                    status=400,
                )

        db.query(Destination).filter(Destination.webhook_id == webhook.id).delete(
            synchronize_session=False
        )
        for url in validated:
            db.add(Destination(url=url, webhook_id=webhook.id))

        webhook.transformation_script = script
        db.commit()
        return RedirectResponse(url=f"/settings/{webhook_id}?saved=true", status_code=303)
    finally:
        db.close()


@router.get("/{path}")
async def show_webhook(path: str, request: Request):
    if path == "favicon.ico":
        raise HTTPException(status_code=404, detail="Not found")

    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login")

    try:
        data = await asyncio.to_thread(_load_webhook_detail, user["id"], path)
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to load webhook")
    if not data:
        raise HTTPException(status_code=404, detail="Webhook not found")

    return templates.TemplateResponse(
        request,
        "webhook_details.html",
        {
            "webhook": data["webhook"],
            "requests": data["requests"],
            "total_requests": data["total_requests"],
            "user": user,
        },
    )


@router.get("/api/webhook/{webhook_url}/requests")
async def get_webhook_requests(
    webhook_url: str, request: Request, db: Session = Depends(get_db),
    offset: int = 0, limit: int = 100,
):
    """API endpoint to get paginated webhook requests"""
    user = require_auth(request)
    if offset < 0 or limit < 1:
        raise HTTPException(status_code=400, detail="Invalid pagination parameters")

    webhook = (
        db.query(Webhook)
        .filter(Webhook.url == webhook_url, Webhook.user_id == user["id"])
        .first()
    )
    if not webhook:
        raise HTTPException(status_code=404, detail="Webhook not found")

    total = (
        db.query(func.count(WebhookRequest.id))
        .filter(WebhookRequest.webhook_id == webhook.id)
        .scalar()
        or 0
    )

    rows = (
        db.query(
            WebhookRequest.id,
            WebhookRequest.timestamp,
            WebhookRequest.method,
            WebhookRequest.status_code,
            WebhookRequest.forward_ok,
            WebhookRequest.response_ms,
            WebhookRequest.transform_error,
            func.length(WebhookRequest.body).label("body_len"),
        )
        .filter(WebhookRequest.webhook_id == webhook.id)
        .order_by(WebhookRequest.timestamp.desc())
        .offset(offset)
        .limit(min(limit, 100))
        .all()
    )

    return JSONResponse(
        {
            "requests": [
                {
                    "id": r.id,
                    "timestamp": _iso_z(r.timestamp),
                    "method": r.method or "POST",
                    "status_code": r.status_code,
                    "forward_ok": r.forward_ok,
                    "response_ms": r.response_ms,
                    "transform_error": r.transform_error,
                    "body_length": r.body_len or 0,
                }
                for r in rows
            ],
            "total": total,
            "offset": offset,
            "limit": limit,
            "has_more": offset + len(rows) < total,
        }
    )


@router.get("/webhook/request/{request_id}")
async def show_request(request_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_auth(request)

    req = db.get(WebhookRequest, request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")

    webhook = (
        db.query(Webhook)
        .filter(Webhook.id == req.webhook_id, Webhook.user_id == user["id"])
        .first()
    )
    if not webhook:
        raise HTTPException(status_code=403, detail="Forbidden")

    try:
        headers = json.loads(req.headers)
    except (json.JSONDecodeError, TypeError):
        headers = {}
    try:
        query_params = json.loads(req.query_params) if req.query_params else {}
    except (json.JSONDecodeError, TypeError):
        query_params = {}

    return JSONResponse(
        {
            "id": req.id,
            "headers": headers,
            "body": req.body,
            "query_params": query_params,
            "timestamp": _iso_z(req.timestamp),
            "method": req.method or "POST",
            "status_code": req.status_code,
            "forward_ok": req.forward_ok,
            "response_ms": req.response_ms,
            "transform_error": req.transform_error,
        }
    )


@router.post("/resend/{request_id}")
async def resend_request(request_id: int, request: Request):
    """Re-queue a stored webhook request (e.g. one whose forwarding failed).

    Reprocessing uses the original headers/body/query/method, but the webhook's
    current destinations and transform script. The worker writes a new request
    row for the new outcome; the original row is kept as history.
    """
    user = require_auth(request)
    require_json(request)
    from app.core import queue

    db = SessionLocal()
    try:
        req = db.get(WebhookRequest, request_id)
        if not req:
            raise HTTPException(status_code=404, detail="Request not found")

        webhook = (
            db.query(Webhook)
            .filter(Webhook.id == req.webhook_id, Webhook.user_id == user["id"])
            .first()
        )
        if not webhook:
            raise HTTPException(status_code=403, detail="Forbidden")

        try:
            headers = json.loads(req.headers)
        except (json.JSONDecodeError, TypeError):
            headers = {}
        if not isinstance(headers, dict):
            headers = {}
        try:
            query_params = json.loads(req.query_params) if req.query_params else {}
        except (json.JSONDecodeError, TypeError):
            query_params = {}
        if not isinstance(query_params, dict):
            query_params = {}

        webhook_id = webhook.id
        body = req.body or ""
        method = req.method or "POST"
    finally:
        db.close()

    try:
        job = queue.enqueue(
            "worker.process_webhook_in_background",
            webhook_id,
            headers,
            body,
            query_params,
            method,
            # Leave room for per-destination retries with backoff (see worker.py).
            job_timeout=400,
            result_ttl=3600,
            failure_ttl=86400,
        )
    except Exception:
        raise HTTPException(status_code=503, detail="Failed to re-queue request, please retry")

    return JSONResponse(
        {"message": "Request re-queued for delivery", "job_id": job.id, "status": "queued"},
        status_code=202,
    )


@router.get("/results/{job_id}")
async def get_results(job_id: str, request: Request):
    """Job status lookup. Requires auth; never exposes job internals."""
    require_auth(request)
    from app.core import queue

    job = queue.fetch_job(job_id)
    if job is None:
        return JSONResponse({"status": "unknown"}, status_code=404)
    status = job.get_status() or "unknown"
    if status == "failed":
        return JSONResponse({"status": "failed"})
    if status == "finished":
        return JSONResponse({"status": "completed"})
    return JSONResponse({"status": status}, status_code=202)


@router.get("/debug/db-status")
async def debug_db_status(request: Request):
    """Debug endpoint. Login + DEBUG mode required; secrets are never exposed."""
    user = require_auth(request)
    if not settings.DEBUG:
        raise HTTPException(status_code=404, detail="Not found")
    _ = user

    from sqlalchemy import inspect
    from app.core import engine

    db = SessionLocal()
    try:
        inspector = inspect(engine)
        tables = inspector.get_table_names()
        webhook_count = db.query(func.count(Webhook.id)).scalar() or 0
        request_count = db.query(func.count(WebhookRequest.id)).scalar() or 0
        # Deliberately omit engine.url: it contains credentials.
        return JSONResponse(
            {
                "tables": tables,
                "webhook_count": webhook_count,
                "request_count": request_count,
                "dialect": engine.dialect.name,
            }
        )
    finally:
        db.close()


@router.get("/debug/failed-jobs")
async def debug_failed_jobs(request: Request):
    """Debug endpoint. Login + DEBUG mode required; no tracebacks exposed."""
    user = require_auth(request)
    if not settings.DEBUG:
        raise HTTPException(status_code=404, detail="Not found")
    _ = user

    try:
        from redis import Redis
        from rq import Queue
        from rq.registry import FailedJobRegistry, StartedJobRegistry
        from app.core.config import settings as app_settings

        raw_conn = Redis.from_url(app_settings.REDIS_URL, decode_responses=False)
        try:
            q = Queue(connection=raw_conn)
            failed_registry = FailedJobRegistry(queue=q)
            started_registry = StartedJobRegistry(queue=q)

            failed_job_ids = failed_registry.get_job_ids()
            started_job_ids = started_registry.get_job_ids()
            pending_job_ids = q.job_ids

            failed_jobs = []
            for job_id in failed_job_ids[:10]:
                job = q.fetch_job(job_id)
                if job:
                    failed_jobs.append(
                        {"id": job_id, "func": job.func_name or None}
                    )

            return JSONResponse(
                {
                    "queue_length": len(pending_job_ids),
                    "pending_jobs": pending_job_ids[:10],
                    "started_count": len(started_job_ids),
                    "started_jobs": started_job_ids[:10],
                    "failed_count": len(failed_job_ids),
                    "failed_jobs": failed_jobs,
                }
            )
        finally:
            raw_conn.close()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="Failed to inspect job registries")
