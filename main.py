#!/usr/bin/env python3
"""
Whook - Webhook Manager
Main application entry point
"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response
from starlette.middleware.sessions import SessionMiddleware

from app.utils.proxy import ProxyHeadersMiddleware

from app.core.config import settings
from app.routes import auth_router, webhooks_router, websocket_router, intake_router
from app.routes.websocket import redis_listener

if settings.uses_default_secret and not settings.DEBUG:
    raise RuntimeError(
        "Refusing to start with the default SECRET_KEY. Set SECRET_KEY in the environment."
    )


async def _retention_loop():
    """Daily purge of webhook requests older than WEBHOOK_RETENTION_DAYS."""
    from app.core import SessionLocal
    from app.utils.retention import purge_old_requests

    while True:
        try:
            await asyncio.sleep(24 * 3600)
            db = SessionLocal()
            try:
                deleted = await asyncio.to_thread(
                    purge_old_requests, db, settings.WEBHOOK_RETENTION_DAYS
                )
                db.commit()
                if deleted:
                    print(f"🧹 Retention purge deleted {deleted} old requests")
            except Exception as e:
                db.rollback()
                print(f"Retention purge failed: {e}")
            finally:
                db.close()
        except asyncio.CancelledError:
            raise


@asynccontextmanager
async def lifespan(app: FastAPI):
    listener_task = asyncio.create_task(redis_listener())
    retention_task = asyncio.create_task(_retention_loop())
    print("✅ Application started successfully")
    print(f"📍 Server running on http://{settings.APP_HOST}:{settings.APP_PORT}")
    try:
        yield
    finally:
        listener_task.cancel()
        retention_task.cancel()
        print("👋 Application shutting down")


# Initialize FastAPI app
app = FastAPI(
    title="Whook - Webhook Manager",
    description="High-performance webhook management system",
    version="2.0.0",
    lifespan=lifespan,
)

# Trust X-Forwarded-* from the local reverse proxy so generated URLs use the
# public scheme/host (must sit behind nginx per nginx.conf in production).
app.add_middleware(ProxyHeadersMiddleware)

# Add session middleware for OAuth
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.SECRET_KEY,
    same_site="lax",
    https_only=False,
)

# Mount static files
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/favicon.ico")
async def favicon():
    """Return empty favicon to prevent 404 errors"""
    return Response(status_code=204)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


# Include routers (intake LAST: its catch-all must never shadow app routes)
app.include_router(auth_router, tags=["Authentication"])
app.include_router(webhooks_router, tags=["Webhooks"])
app.include_router(websocket_router, tags=["WebSocket"])
app.include_router(intake_router, tags=["Intake"])


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host=settings.APP_HOST,
        port=settings.APP_PORT,
        reload=settings.DEBUG
    )
