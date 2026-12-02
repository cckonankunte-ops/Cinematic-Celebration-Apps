"""CLI job: expire pending bookings older than PENDING_HOLD_MINUTES.

Run every minute by cron or a systemd timer:

    python -m app.jobs.expire_pending

The job is idempotent (a second immediate run is a no-op) and opens its own
database session. It never uses an in-process scheduler.
"""

from __future__ import annotations

from app.core.db import SessionLocal
from app.core.logging import get_logger
from app.services.booking import expire_pending_bookings
from app.services.email import send_confirmation
from app.services.payment_gateway import reconcile_before_expiry

log = get_logger("app.jobs.expire_pending")


def main() -> int:
    """Expire overdue pending bookings and return the number expired."""
    db = SessionLocal()
    try:
        count = expire_pending_bookings(db)
        report = reconcile_before_expiry(db)
        log.info(
            "expire_pending_completed",
            expired=count,
            gateway_expired=len(report.expired),
            gateway_accepted=len(report.accepted),
            gateway_skipped=len(report.skipped),
        )
        for booking_id in report.accepted:
            try:
                send_confirmation(booking_id)
            except Exception:  # noqa: BLE001 - email must never fail the job
                log.warning("confirmation_email_failed", booking_id=booking_id)
        return count + len(report.expired)
    finally:
        db.close()


if __name__ == "__main__":
    main()
