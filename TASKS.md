# Whook — Review Findings Task List

Source: code review of `main.py`, `worker.py`, `app/**`, `templates/*`, `static/js/*`,
`docker-compose.yml`, `Dockerfile`, `nginx.conf`, `requirements.txt` / `pyproject.toml`.
Status legend: `[x]` fixed · `[ ]` open. (All items below are fixed on `main`.)

## 1. Critical — security

- [x] **SEC-01 — Public debug endpoints leak secrets.** `GET /debug/db-status` returned the full
  `engine.url` (DB password) plus table/row counts; `GET /debug/failed-jobs` exposed job internals
  and tracebacks. No auth. → Gated behind login + `DEBUG`, secret masked, traceback removed.
  (`app/routes/webhooks.py`)
- [x] **SEC-02 — Stored XSS in body viewer.** `highlightJSON()` assigned attacker-controlled webhook
  body to `innerHTML` without escaping. → Escape-before-highlight. (`static/js/webhook_details.js`)
- [x] **SEC-03 — WebSocket broadcasts every user's events to everyone.** `/ws` had no auth and
  `redis_listener()` fanned out globally; filtering was client-side only. → Session-authenticated
  sockets, per-user connection map, server-side targeted delivery (event carries `user_id`).
  (`app/routes/websocket.py`, `app/utils/websocket.py`, `worker.py`)
- [x] **SEC-04 — SSRF + credential forwarding via destinations.** Any URL accepted; worker forwarded
  original headers (`Authorization`, cookies) with redirects followed. → URL validation
  (http/https only, blocks localhost/private/link-local/metadata IPs, DNS-checked), sensitive headers
  stripped, `allow_redirects=False`. (`app/routes/webhooks.py`, `worker.py`)
- [x] **SEC-05 — `time`/`csv` handed to RestrictedPython transform scripts.** `time.sleep` = worker
  DoS; RestrictedPython is not a sandbox boundary. → Transform runs in an isolated process with a
  5s timeout; script globals reduced to `json` (+ safe builtins); script length capped at save;
  output size capped. (`worker.py`, `app/routes/webhooks.py`)
- [x] **SEC-06 — No CSRF protection** (docs falsely claimed Starlette provides it). Settings form was
  a bare session-cookie POST. → CSRF token on settings form + validation; JSON endpoints require
  `Content-Type: application/json`; session cookie `SameSite=lax`. (`app/routes/webhooks.py`,
  `templates/settings.html`, `main.py`)
- [x] **SEC-07 — `init_db.py` interpolated `db_name` into SQL via f-string.** → Quoted identifiers.
  (`init_db.py`)
- [x] **SEC-08 — `/results/{job_id}` unauthenticated, leaked job internals.** → Requires auth.
  (`app/routes/webhooks.py`)
- [x] **SEC-09 — Insecure defaults accepted in production.** Default `SECRET_KEY` + `DEBUG=False`
  booted fine. → Fail fast on default secret when not in debug. (`app/core/config.py`, `main.py`)

## 2. High — bugs / data loss / correctness

- [x] **BUG-01 — Compose never runs the worker.** Jobs queued, nothing processed. → `worker` service
  added to `docker-compose.yml`.
- [x] **BUG-02 — App starts before the DB.** `depends_on` only covered Redis. → Healthcheck-gated
  DB dependency for both profiles.
- [x] **BUG-03 — Unbounded ingestion, no retention.** No body limit, no rate limit,
  `WEBHOOK_RETENTION_DAYS` defined but never enforced. → `MAX_BODY_BYTES` (1 MiB, 413 over),
  per-webhook rate limit (120/min, 429 + `Retry-After`), daily retention purge
  (`app/utils/retention.py`, scheduled in `main.py` lifespan).
- [x] **BUG-04 — Redis down = payload silently lost (500).** → Intake returns 503 so senders retry;
  enqueue failure logged. (`app/routes/intake.py`)
- [x] **BUG-05 — Fake success metrics.** `success: True` on any HTTP status; UI hardcoded `100%`,
  `200 OK`, `POST`, `245ms`; status filter dead. → `WebhookRequest` gains `status_code`,
  `forward_ok`, `response_ms`, `transform_error`, `method`; worker forwards synchronously and records
  real outcomes; UI renders them; success rate computed from data. (models, worker, routes,
  templates, JS; `init_db.py` migrates existing DBs)
- [x] **BUG-06 — "TOTAL REQUESTS (24h)" was all-time.** → Real 24h count. (`app/routes/webhooks.py`,
  `templates/index.html`)
- [x] **BUG-07 — Hardcoded `http://127.1.1.0:5000/...` webhook URL.** Wrong IP, scheme, host.
  → `PUBLIC_BASE_URL` setting with `request.base_url` fallback; `ProxyHeadersMiddleware` so
  scheme/host are correct behind nginx. Name validated (non-empty, ≤100); URL-collision retries.
- [x] **BUG-08 — Pause is a blind toggle (races).** → Idempotent `{url, active}` (legacy toggle kept
  when `active` omitted). (`app/routes/webhooks.py`, `static/js/index.js`)
- [x] **BUG-09 — Sync SQLAlchemy inside `async` routes blocks the loop.** → List/detail reads moved
  to `asyncio.to_thread` returning plain dicts (also fixes N+1 via aggregate queries and the
  detached-instance hazard); remaining routes use `try/finally` sessions.
- [x] **BUG-10 — DB sessions leak on exceptions.** `db.close()` on happy paths only; `get_db`
  defined but unused. → `try/finally` everywhere + `Depends(get_db)` on JSON APIs.
- [x] **BUG-11 — Detached ORM objects handed to Jinja.** → Routes pass plain dicts.
- [x] **BUG-12 — Deprecated APIs.** `@app.on_event` (removed in modern FastAPI), `Query.get()`,
  naive `datetime.utcnow()`, ad-hoc `"Z"` suffixing. → `lifespan`, `Session.get()`,
  timezone-aware `datetime.now(timezone.utc)`, consistent ISO-8601.
- [x] **BUG-13 — Malformed JSON bodies → 500.** `await request.json()` unguarded. → 400 with message.
- [x] **BUG-14 — Catch-all intake routes shadow future routes.** `POST /{path:path}` + `GET /{path}`
  live in the main router. → Intake moved to its own router included **last**.
  (`app/routes/intake.py`, `app/routes/__init__.py`, `main.py`)
- [x] **BUG-15 — OAuth fragility.** `token.get('userinfo')` assumed; duplicate-email
  `IntegrityError` → 500. → `userinfo`-endpoint fallback; integrity handled. (`app/routes/auth.py`)

## 3. Medium — anti-patterns / perf / UI / infra

- [x] **UP-01 — N+1 on dashboard** (COUNT + latest per webhook). → Single grouped aggregate.
- [x] **UP-02 — Details page loads 100 full bodies for the list.** → `defer(body)` for list queries.
- [x] **UP-03 — Paused webhooks returned bare 200.** → 200 with explicit `{"status": "paused"}`
  (sender-friendly; documented) and nothing queued.
- [x] **UP-04 — Silent transform fallback.** Non-JSON bodies / bad scripts forwarded original with
  only a log line. → `transform_error` stored per request and shown in UI.
- [x] **UP-05 — `sl-textarea value="..."` misuse** breaks on multiline scripts/quotes. → Content
  between tags; error banner slot. (`templates/settings.html`)
- [x] **UP-06 — Duplicated WebSocket code, reconnect storm** (`setInterval` new socket every 2s),
  keeps reconnecting after logout. → Shared backoff logic in both clients, stops on 4401/4403.
- [x] **UP-07 — `showRequest` race** (overlapping fetches overwrite). → `AbortController`.
- [x] **UP-08 — Dashboard search is client-side only; no result cap.** → Server-side `q` filter +
  500-row cap.
- [x] **UP-09 — Create dialog auto-reloads, stealing the copied URL; `alert()` validation.**
  → URL preview stays with explicit Done; inline error.
- [x] **UP-10 — Copy-URL uses raw `request.url`** (wrong scheme/host behind proxy). → Proxy headers
  middleware.
- [x] **INFRA-01 — Dockerfile runs as root, no HEALTHCHECK, ships `.env`/`wh.db`, ignores `uv.lock`,
  dual dependency sources drifted (`aiosqlite`).** → Non-root user, healthcheck, `.dockerignore`,
  aligned deps.
- [x] **INFRA-02 — Unbounded `>=` deps; unused `websockets`; dual pg drivers.**
  → Pinned floor versions kept, `websockets` dropped (Starlette provides WS), driver choice
  documented.
- [x] **INFRA-03 — `nginx.conf` unused placeholder with `7d` WS timeouts.** → Optional compose
  profile + sane timeouts.
- [x] **INFRA-04 — Redis/DB engines connect at import; no timeouts/retries.** → Socket/connect
  timeouts, health checks, lazy pubsub (already lazy; kept).
- [x] **INFRA-05 — `run.sh` multi-process in one container (PID1/signals).** → Documented as
  local-dev only; compose uses separate services.
- [x] **DOC-01 — `ARCHITECTURE.md` claimed CSRF, pytest suites, alembic, pooling numbers, caching
  that don't exist.** → Corrected to match reality.
