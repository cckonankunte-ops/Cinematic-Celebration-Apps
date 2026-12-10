"""CLI job: send queued Meta server events (Conversions API).

Run every minute by cron:

    python -m app.jobs.deliver_meta_events

Short-lived, opens its own session, safe to run twice at once (rows are claimed with
SKIP LOCKED) and twice in a row (sent rows are never sent again). Exits 0 when there
is nothing to do or server events are off.
"""

from __future__ import annotations

from app.core.db import SessionLocal
from app.core.logging import get_logger
from app.services.meta_delivery import deliver_pending

log = get_logger("app.jobs.deliver_meta_events")


def main() -> int:
    db = SessionLocal()
    try:
        report = deliver_pending(db)
        log.info(
            "meta_delivery_completed",
            skipped_reason=report.skipped_reason,
            claimed=report.claimed,
            sent=report.sent,
            retrying=report.retrying,
            failed=report.failed,
            too_old=report.too_old,
            recovered=report.recovered,
        )
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
