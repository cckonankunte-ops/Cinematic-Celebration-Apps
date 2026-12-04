"""Send queued Meta server events (the outbox), with retries.

One run:

1. Return rows stuck ``sending`` for over 10 minutes (a crashed run) to ``pending``.
2. Stop if server events are off, there is no Pixel ID, or no token.
3. Mark ``failed`` (``too_old``) any pending row whose event is close to Meta's 7-day
   limit, so it can never make Meta reject a request.
4. Claim a batch with ``FOR UPDATE SKIP LOCKED`` and mark it ``sending`` (two runs never
   take the same row).
5. Send each row on its own, with no database transaction open during the call, and
   save each result in its own transaction, guarded by ``claimed_at``.
6. Once a day, clear old IP addresses, browsers and payloads.

Meta also drops a repeated ``event_id``, so a row resent after a crash is harmless.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import get_logger
from app.integrations import meta_capi
from app.models.meta_event import MetaContext, MetaEvent
from app.services import meta_tracking
from app.services.meta_payload import safe_text

log = get_logger("app.services.meta_delivery")

STALE_AFTER = timedelta(minutes=10)
# Meta refuses events older than 7 days; stop a few hours short of that.
TOO_OLD_AFTER = timedelta(days=6, hours=20)
BACKOFF_BASE_SECONDS = 60
BACKOFF_CAP_SECONDS = 6 * 60 * 60
CONTEXT_KEEP = timedelta(days=30)
PAYLOAD_KEEP = timedelta(days=90)


@dataclass
class DeliveryReport:
    skipped_reason: str | None = None
    recovered: int = 0
    too_old: int = 0
    claimed: int = 0
    sent: int = 0
    retrying: int = 0
    failed: int = 0


def backoff_seconds(attempt_count: int) -> int:
    """1 minute, then doubling, at most 6 hours (attempt_count is after the attempt)."""
    exponent = max(0, min(attempt_count - 1, 30))
    return min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2**exponent)


def _now() -> datetime:
    return datetime.now(UTC)


def recover_stuck(db: Session, *, now: datetime) -> int:
    result = db.execute(
        update(MetaEvent)
        .where(MetaEvent.status == "sending", MetaEvent.claimed_at < now - STALE_AFTER)
        .values(status="pending", claimed_at=None)
    )
    db.commit()
    return result.rowcount or 0


def fail_too_old(db: Session, *, now: datetime) -> int:
    result = db.execute(
        update(MetaEvent)
        .where(MetaEvent.status == "pending", MetaEvent.event_time < now - TOO_OLD_AFTER)
        .values(status="failed", last_error="too_old: over Meta's 7-day limit")
    )
    db.commit()
    return result.rowcount or 0


def claim_batch(db: Session, *, now: datetime, limit: int) -> list[tuple[int, datetime]]:
    ids = list(
        db.execute(
            select(MetaEvent.id)
            .where(MetaEvent.status == "pending", MetaEvent.next_attempt_at <= now)
            .order_by(MetaEvent.next_attempt_at, MetaEvent.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).scalars()
    )
    if not ids:
        db.commit()
        return []
    db.execute(
        update(MetaEvent)
        .where(MetaEvent.id.in_(ids))
        .values(status="sending", claimed_at=now)
    )
    db.commit()
    return [(event_id, now) for event_id in ids]


def _apply(
    db: Session,
    *,
    row_id: int,
    claimed_at: datetime,
    result: meta_capi.MetaResult,
    now: datetime,
) -> str:
    row = db.execute(
        select(MetaEvent)
        .where(
            MetaEvent.id == row_id,
            MetaEvent.status == "sending",
            MetaEvent.claimed_at == claimed_at,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if row is None:  # recovered as stuck and taken by another run meanwhile
        db.rollback()
        return "lost"
    row.attempt_count += 1
    row.last_http_status = result.http_status
    row.claimed_at = None
    text = safe_text(result.body, secrets=[settings.META_CAPI_ACCESS_TOKEN or ""])
    if result.outcome == "sent":
        row.status = "sent"
        row.sent_at = now
        row.last_error = None
        outcome = "sent"
    elif result.outcome == "retry" and row.attempt_count < settings.META_MAX_ATTEMPTS:
        row.status = "pending"
        row.next_attempt_at = now + timedelta(seconds=backoff_seconds(row.attempt_count))
        row.last_error = text
        outcome = "retrying"
    else:
        row.status = "failed"
        row.last_error = text
        outcome = "failed"
    db.commit()
    log.info(
        "meta_event_attempt",
        event_name=row.event_name,
        event_id=row.event_id,
        status=row.status,
        attempt_count=row.attempt_count,
        http_status=result.http_status,
    )
    return outcome


def housekeeping(db: Session, *, now: datetime) -> None:
    """Clear personal details that are no longer needed (R12)."""
    db.execute(
        update(MetaContext)
        .where(
            MetaContext.captured_at < now - CONTEXT_KEEP,
            (MetaContext.client_ip.is_not(None)) | (MetaContext.user_agent.is_not(None)),
        )
        .values(client_ip=None, user_agent=None)
    )
    db.execute(
        update(MetaEvent)
        .where(
            MetaEvent.status.in_(("sent", "failed")),
            MetaEvent.created_at < now - PAYLOAD_KEEP,
            MetaEvent.payload.is_not(None),
        )
        .values(payload=None)
    )
    db.commit()


def deliver_pending(
    db: Session,
    *,
    client: meta_capi.MetaClient | None = None,
    now: datetime | None = None,
) -> DeliveryReport:
    clock_fixed = now is not None
    now = now or _now()
    report = DeliveryReport()
    report.recovered = recover_stuck(db, now=now)
    # Retention runs even while server events are off (R12).
    if now.hour == 3 and now.minute < 2:  # about once a day (cron runs every minute)
        housekeeping(db, now=now)

    settings_row = meta_tracking._row(db)
    if not meta_tracking.server_events_active(db) or settings_row is None:
        report.skipped_reason = (
            "no_token" if not meta_tracking.token_configured() else "server_events_off"
        )
        db.rollback()
        return report
    pixel_id = settings_row.pixel_id or ""
    test_event_code = settings_row.test_event_code
    db.rollback()

    report.too_old = fail_too_old(db, now=now)
    claimed = claim_batch(db, now=now, limit=settings.META_BATCH_SIZE)
    report.claimed = len(claimed)

    client = client or meta_capi.get_meta_client()
    for row_id, claimed_at in claimed:
        payload = db.execute(
            select(MetaEvent.payload).where(MetaEvent.id == row_id)
        ).scalar_one()
        db.rollback()  # no transaction open while Meta is called
        if payload is None:
            result = meta_capi.MetaResult("failed", None, "missing payload")
        else:
            try:
                result = client.send_event(
                    pixel_id=pixel_id, event=payload, test_event_code=test_event_code
                )
            except Exception as exc:  # noqa: BLE001 - one bad send never stops the run
                result = meta_capi.MetaResult("retry", None, type(exc).__name__)
        applied_at = now if clock_fixed else _now()
        outcome = _apply(
            db, row_id=row_id, claimed_at=claimed_at, result=result, now=applied_at
        )
        if outcome == "sent":
            report.sent += 1
        elif outcome == "retrying":
            report.retrying += 1
        elif outcome == "failed":
            report.failed += 1
    return report
