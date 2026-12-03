"""Data-retention purge for old webhook requests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models import WebhookRequest


def purge_old_requests(db, retention_days: int) -> int:
    if retention_days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=retention_days)
    return (
        db.query(WebhookRequest)
        .filter(WebhookRequest.timestamp < cutoff)
        .delete(synchronize_session=False)
    )
