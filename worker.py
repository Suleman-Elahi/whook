import json
import logging
import multiprocessing as mp
import os
import queue as queue_module
import random
import time
from datetime import datetime, timezone

import requests
from redis import Redis
from rq import Worker, Queue
from RestrictedPython import compile_restricted, safe_globals
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

load_dotenv()

logging.basicConfig(level=logging.WARNING, format='%(levelname)s: %(message)s')
logger = logging.getLogger(__name__)

from app.models import Webhook, WebhookRequest

DATABASE_URL = os.getenv('DATABASE_URL', 'sqlite:///wh.db')
REDIS_URL = os.getenv('REDIS_URL', 'redis://localhost:6379/0')
DB_POOL_SIZE = int(os.getenv('DB_POOL_SIZE', '5'))
DB_MAX_OVERFLOW = int(os.getenv('DB_MAX_OVERFLOW', '10'))
FORWARD_TIMEOUT = int(os.getenv('FORWARD_TIMEOUT_SECONDS', '10'))
TRANSFORM_TIMEOUT = int(os.getenv('TRANSFORM_TIMEOUT_SECONDS', '5'))
MAX_TRANSFORM_OUTPUT = 1024 * 1024  # 1 MiB cap on transform output

# Transient delivery failures are retried in-process with exponential backoff.
# Keeping retries here (instead of RQ's Retry) avoids duplicate request rows and
# duplicate WebSocket notifications for a single delivery.
FORWARD_MAX_ATTEMPTS = max(1, int(os.getenv('FORWARD_MAX_ATTEMPTS', '3')))
FORWARD_RETRY_BASE_DELAY = max(0.0, float(os.getenv('FORWARD_RETRY_BASE_DELAY', '1.0')))
FORWARD_RETRY_MAX_DELAY = max(
    FORWARD_RETRY_BASE_DELAY, float(os.getenv('FORWARD_RETRY_MAX_DELAY', '30'))
)

if DATABASE_URL.startswith("sqlite"):
    worker_engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False, "timeout": 30},
        echo=False
    )
else:
    worker_pool_size = max(2, DB_POOL_SIZE // 4)
    worker_max_overflow = max(5, DB_MAX_OVERFLOW // 4)
    worker_engine = create_engine(
        DATABASE_URL,
        pool_size=worker_pool_size,
        max_overflow=worker_max_overflow,
        pool_pre_ping=True,
        pool_recycle=300,
        pool_timeout=30,
        echo=False
    )

WorkerSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=worker_engine, expire_on_commit=False)

conn = Redis.from_url(
    REDIS_URL, decode_responses=False,
    socket_connect_timeout=5, socket_timeout=10, health_check_interval=30,
)
pubsub_conn = Redis.from_url(
    REDIS_URL, decode_responses=True,
    socket_connect_timeout=5, socket_timeout=10, health_check_interval=30,
)
queue = Queue(connection=conn)

# Headers that must never be forwarded to destinations.
SENSITIVE_HEADERS = {
    'authorization', 'proxy-authorization', 'cookie', 'set-cookie',
    'x-api-key', 'api-key',
}

# RestrictedPython is not a sandbox boundary on its own: transforms run in a
# short-lived child process with a hard timeout so a hostile/buggy script
# (infinite loop, sleep bomb) cannot wedge the worker. Only `json` is exposed.
# The child target lives in app.utils.transform_sandbox so spawn can import it.
from app.utils.transform_sandbox import child_main as _transform_child_main


def run_transform(script: str, body: str, timeout: int) -> tuple[str, str | None]:
    """Run a user transform in an isolated process. Returns (body, error)."""
    try:
        data_json = body
        json.loads(body)  # validate JSON first; transform only handles JSON
    except (json.JSONDecodeError, TypeError) as e:
        return body, f"Body is not JSON, transform skipped: {e}"

    ctx = mp.get_context("spawn")
    out: mp.Queue = ctx.Queue()
    proc = ctx.Process(target=_transform_child_main, args=(script, body, out))
    proc.start()
    proc.join(timeout)
    if proc.is_alive():
        proc.terminate()
        proc.join(5)
        return body, f"Transform timed out after {timeout}s"
    try:
        ok, payload, error = out.get_nowait()
    except queue_module.Empty:
        return body, "Transform produced no result"
    if not ok:
        return body, error
    if payload is not None and len(payload) > MAX_TRANSFORM_OUTPUT:
        return body, f"Transform output too large ({len(payload)} bytes)"
    return payload, None


def _is_retryable(status_code: int | None) -> bool:
    """429 (rate limited) and 5xx are transient; other 4xx are client errors."""
    return status_code == 429 or (status_code is not None and 500 <= status_code < 600)


def forward_to_destination(dest_url, transformed_body, headers, timeout=FORWARD_TIMEOUT):
    """Forward to one destination, retrying transient failures with backoff.

    Returns a real outcome dict, including the number of attempts it took.
    response_ms is end-to-end time (including backoff delays between attempts).
    """
    started = time.monotonic()

    # Never forward credentials/internal headers; never follow redirects
    # (redirect-following is a classic SSRF amplifier).
    forward_headers = {
        k: v for k, v in headers.items()
        if k.lower() not in SENSITIVE_HEADERS | {'host', 'content-length'}
    }
    if 'content-type' not in [k.lower() for k in forward_headers.keys()]:
        forward_headers['Content-Type'] = 'application/json'

    last_error = None
    for attempt in range(1, FORWARD_MAX_ATTEMPTS + 1):
        try:
            resp = requests.post(
                dest_url, data=transformed_body, headers=forward_headers,
                timeout=timeout, allow_redirects=False,
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            if 200 <= resp.status_code < 300:
                if attempt > 1:
                    logger.info(f"Forward to {dest_url} succeeded on attempt {attempt}")
                return {'url': dest_url, 'status': resp.status_code, 'success': True,
                        'response_ms': elapsed_ms, 'attempts': attempt}

            last_error = f"HTTP {resp.status_code}"
            if not _is_retryable(resp.status_code) or attempt == FORWARD_MAX_ATTEMPTS:
                logger.error(f"Forward failed: {dest_url} - {last_error} (attempt {attempt})")
                return {'url': dest_url, 'status': resp.status_code, 'error': last_error,
                        'success': False, 'response_ms': elapsed_ms, 'attempts': attempt}
        except requests.RequestException as e:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            last_error = str(e)[:500]
            if attempt == FORWARD_MAX_ATTEMPTS:
                logger.error(f"Forward failed: {dest_url} - {last_error} (attempt {attempt})")
                return {'url': dest_url, 'error': last_error, 'success': False,
                        'response_ms': elapsed_ms, 'attempts': attempt}

        # 1s, 2s, 4s... capped, plus up to 25% jitter to avoid lockstep retries.
        delay = min(FORWARD_RETRY_BASE_DELAY * (2 ** (attempt - 1)), FORWARD_RETRY_MAX_DELAY)
        delay += delay * random.uniform(0, 0.25)
        logger.warning(
            f"Forward to {dest_url} failed ({last_error}); retrying in {delay:.1f}s "
            f"(attempt {attempt + 1}/{FORWARD_MAX_ATTEMPTS})"
        )
        time.sleep(delay)

    # Defensive fallback; the loop returns on the final attempt in all branches.
    return {'url': dest_url, 'error': last_error or 'unknown error', 'success': False,
            'response_ms': int((time.monotonic() - started) * 1000),
            'attempts': FORWARD_MAX_ATTEMPTS}


def process_webhook_in_background(webhook_id, headers, body, query_params=None, method="POST"):
    """Background task: record intake, run transform, forward synchronously.

    Forwarding happens HERE (not as extra queued jobs) so the request row
    records the real outcome (status code, latency) instead of fake 200/100%.
    """
    from sqlalchemy.orm import joinedload
    from contextlib import contextmanager

    @contextmanager
    def get_db_session():
        session = WorkerSessionLocal()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    if method not in ("POST", "PUT", "PATCH", "DELETE"):
        method = "POST"

    try:
        with get_db_session() as db:
            webhook = db.query(Webhook).options(joinedload(Webhook.destinations)).filter(Webhook.id == webhook_id).first()

            if not webhook:
                logger.error(f"Webhook {webhook_id} not found")
                return None

            query_params_json = json.dumps(query_params) if query_params else None

            # Transform first so transform_error is recorded with the intake row.
            transformed_body = body
            transform_error = None
            transformation_script = webhook.transformation_script
            if transformation_script and transformation_script.strip():
                transformed_body, transform_error = run_transform(
                    transformation_script, body or "", TRANSFORM_TIMEOUT
                )
                if transform_error:
                    logger.warning(f"Transform error on webhook {webhook_id}: {transform_error}")

            destination_urls = [dest.url for dest in webhook.destinations]

            # Forward synchronously and record the real outcome.
            overall_ok: bool | None = None
            status_code: int | None = None
            response_ms: int | None = None
            if destination_urls:
                results = [
                    forward_to_destination(url, transformed_body, headers)
                    for url in destination_urls
                ]
                overall_ok = all(r.get("success") for r in results)
                first_with_status = next((r for r in results if "status" in r), None)
                status_code = first_with_status["status"] if first_with_status else None
                response_ms = max((r.get("response_ms") or 0) for r in results)

            new_request = WebhookRequest(
                webhook_id=webhook_id,
                headers=json.dumps(headers),
                body=body,
                query_params=query_params_json,
                timestamp=datetime.now(timezone.utc).replace(tzinfo=None),
                method=method,
                status_code=status_code,
                forward_ok=overall_ok,
                response_ms=response_ms,
                transform_error=transform_error,
            )
            db.add(new_request)
            db.flush()

            request_id = new_request.id
            owner_id = webhook.user_id
            webhook_url = webhook.url
            request_timestamp = new_request.timestamp.isoformat() + "Z"

        # Notify clients (targeted: includes owner + webhook id for server-side fan-out)
        try:
            notification = {
                'type': 'new_webhook_request',
                'user_id': owner_id,
                'webhook_id': webhook_id,
                'webhook_url': webhook_url,
                'request_id': request_id,
                'timestamp': request_timestamp,
                'body_length': len(body) if body else 0,
                'method': method,
                'status_code': status_code,
                'forward_ok': overall_ok,
                'response_ms': response_ms,
                'transform_error': transform_error,
            }
            pubsub_conn.publish('webhook_events', json.dumps(notification))
        except Exception:
            pass

        return request_id

    except Exception as e:
        logger.error(f"Process webhook error: {e}")
        return None


if __name__ == '__main__':
    worker = Worker([queue], connection=conn, log_job_description=False)
    worker.work(with_scheduler=False)
