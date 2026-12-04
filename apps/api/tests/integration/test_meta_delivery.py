"""Meta server events, part 2: the delivery job (real PostgreSQL, fake Meta client).

Covers part2-requirements R7 and R12: send, retry with backoff, give up, too old,
stuck-row recovery, two runs at once, nothing sent twice, switched off, retention.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.integrations.meta_capi import MetaResult
from app.models.meta_event import MetaContext, MetaEvent
from app.models.meta_settings import MetaSettings
from app.services import meta_delivery
from app.services.meta_delivery import backoff_seconds, deliver_pending
from tests.factories import make_location

pytestmark = pytest.mark.integration

PIXEL = "1044754388639823"
TOKEN = "EAAtesttokenvalue1234567890abcdef"
NOW = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


class FakeClient:
    """Records every send and answers from a queue of results (default: sent)."""

    def __init__(self, *results: MetaResult | Exception) -> None:
        self.results = list(results)
        self.calls: list[dict] = []

    def send_event(self, *, pixel_id: str, event: dict, test_event_code: str | None):
        self.calls.append(
            {"pixel_id": pixel_id, "event": event, "test_event_code": test_event_code}
        )
        result = self.results.pop(0) if self.results else MetaResult("sent", 200, "{}")
        if isinstance(result, Exception):
            raise result
        return result

    def check_connection(self, *, pixel_id: str) -> MetaResult:  # pragma: no cover
        return MetaResult("sent", 200, "{}")


@pytest.fixture
def server_on(db: Session, monkeypatch: pytest.MonkeyPatch) -> MetaSettings:
    monkeypatch.setattr(settings, "META_CAPI_ACCESS_TOKEN", TOKEN)
    row = MetaSettings(id=1, enabled=True, pixel_id=PIXEL, server_enabled=True)
    db.add(row)
    db.commit()
    return row


def add_event(db: Session, n: int = 1, **kwargs) -> list[MetaEvent]:
    rows = []
    for i in range(n):
        values = {
            "event_name": "Lead",
            "event_id": f"lead-{i:032x}",
            "payload": {"event_name": "Lead", "event_id": f"lead-{i:032x}"},
            "event_time": NOW - timedelta(minutes=5),
            "next_attempt_at": NOW - timedelta(minutes=1),
            **kwargs,
        }
        row = MetaEvent(**values)
        db.add(row)
        rows.append(row)
    db.commit()
    return rows


def fresh(db: Session, row: MetaEvent) -> MetaEvent:
    db.expire_all()
    return db.execute(select(MetaEvent).where(MetaEvent.id == row.id)).scalar_one()


# --- backoff ---------------------------------------------------------------------------
def test_backoff_starts_at_a_minute_doubles_and_caps_at_six_hours() -> None:
    assert [backoff_seconds(n) for n in (1, 2, 3, 4)] == [60, 120, 240, 480]
    assert backoff_seconds(9) == 60 * 2**8  # still under the cap
    assert backoff_seconds(10) == 6 * 60 * 60
    assert backoff_seconds(1000) == 6 * 60 * 60


# --- send ------------------------------------------------------------------------------
def test_a_pending_event_is_sent_once(db: Session, server_on: MetaSettings) -> None:
    (row,) = add_event(db)
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW)

    assert report.sent == 1 and report.claimed == 1
    assert client.calls[0]["pixel_id"] == PIXEL
    assert client.calls[0]["event"]["event_id"] == row.event_id
    assert client.calls[0]["test_event_code"] is None
    saved = fresh(db, row)
    assert saved.status == "sent" and saved.sent_at == NOW
    assert saved.attempt_count == 1 and saved.last_http_status == 200
    assert saved.claimed_at is None and saved.last_error is None


def test_a_second_run_sends_nothing(db: Session, server_on: MetaSettings) -> None:
    add_event(db, 2)
    deliver_pending(db, client=FakeClient(), now=NOW)
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW + timedelta(minutes=1))

    assert report.claimed == 0 and client.calls == []


def test_the_test_event_code_is_passed_when_set(
    db: Session, server_on: MetaSettings
) -> None:
    server_on.test_event_code = "TEST12345"
    db.commit()
    add_event(db)
    client = FakeClient()

    deliver_pending(db, client=client, now=NOW)

    assert client.calls[0]["test_event_code"] == "TEST12345"


def test_not_yet_due_rows_wait(db: Session, server_on: MetaSettings) -> None:
    add_event(db, next_attempt_at=NOW + timedelta(minutes=5))
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW)

    assert report.claimed == 0 and client.calls == []


def test_batch_size_limits_one_run(
    db: Session, server_on: MetaSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "META_BATCH_SIZE", 2)
    add_event(db, 5)
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW)

    assert report.sent == 2 and len(client.calls) == 2


# --- retry and failure ----------------------------------------------------------------
@pytest.mark.parametrize(
    "result",
    [
        MetaResult("retry", 429, "rate limited"),
        MetaResult("retry", 503, "unavailable"),
        MetaResult("retry", None, "ReadTimeout"),
    ],
)
def test_retryable_answers_wait_and_try_again(
    db: Session, server_on: MetaSettings, result: MetaResult
) -> None:
    (row,) = add_event(db)

    report = deliver_pending(db, client=FakeClient(result), now=NOW)

    assert report.retrying == 1
    saved = fresh(db, row)
    assert saved.status == "pending" and saved.attempt_count == 1
    assert saved.next_attempt_at == NOW + timedelta(seconds=60)
    assert saved.last_http_status == result.http_status
    assert saved.claimed_at is None

    # Not due yet one second later; sent once the wait is over.
    assert deliver_pending(db, client=FakeClient(), now=NOW + timedelta(seconds=59)).claimed == 0
    later = deliver_pending(db, client=FakeClient(), now=NOW + timedelta(seconds=61))
    assert later.sent == 1
    assert fresh(db, row).attempt_count == 2


def test_an_exception_from_the_client_is_retried(
    db: Session, server_on: MetaSettings
) -> None:
    (row,) = add_event(db)

    report = deliver_pending(db, client=FakeClient(RuntimeError("boom")), now=NOW)

    assert report.retrying == 1
    saved = fresh(db, row)
    assert saved.status == "pending" and saved.last_error == "RuntimeError"


def test_other_4xx_fails_without_retry(db: Session, server_on: MetaSettings) -> None:
    (row,) = add_event(db)
    body = '{"error":{"message":"Invalid parameter","access_token":"' + TOKEN + '"}}'

    report = deliver_pending(db, client=FakeClient(MetaResult("failed", 400, body)), now=NOW)

    assert report.failed == 1
    saved = fresh(db, row)
    assert saved.status == "failed" and saved.last_http_status == 400
    assert TOKEN not in (saved.last_error or "")
    assert "Invalid parameter" in (saved.last_error or "")


def test_gives_up_after_the_last_attempt(db: Session, server_on: MetaSettings) -> None:
    (row,) = add_event(db, attempt_count=settings.META_MAX_ATTEMPTS - 1)

    report = deliver_pending(db, client=FakeClient(MetaResult("retry", 500, "x")), now=NOW)

    assert report.failed == 1
    saved = fresh(db, row)
    assert saved.status == "failed" and saved.attempt_count == settings.META_MAX_ATTEMPTS


def test_events_near_the_seven_day_limit_are_never_sent(
    db: Session, server_on: MetaSettings
) -> None:
    (old,) = add_event(db, event_time=NOW - timedelta(days=6, hours=21))
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW)

    assert report.too_old == 1 and client.calls == []
    saved = fresh(db, old)
    assert saved.status == "failed" and saved.last_error.startswith("too_old")


def test_a_missing_payload_fails(db: Session, server_on: MetaSettings) -> None:
    (row,) = add_event(db, payload=None)
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW)

    assert report.failed == 1 and client.calls == []
    assert fresh(db, row).status == "failed"


# --- stuck rows and two runs ------------------------------------------------------------
def test_rows_stuck_sending_are_recovered_and_sent(
    db: Session, server_on: MetaSettings
) -> None:
    (stuck,) = add_event(db, status="sending", claimed_at=NOW - timedelta(minutes=11))
    (recent,) = add_event(
        db,
        event_id="lead-recent",
        status="sending",
        claimed_at=NOW - timedelta(minutes=2),
    )
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW)

    assert report.recovered == 1 and report.sent == 1
    assert fresh(db, stuck).status == "sent"
    assert fresh(db, recent).status == "sending"  # another run may still own it


def test_a_late_result_for_a_reclaimed_row_is_ignored(
    db: Session, server_on: MetaSettings
) -> None:
    (row,) = add_event(db, status="sending", claimed_at=NOW)

    outcome = meta_delivery._apply(
        db,
        row_id=row.id,
        claimed_at=NOW - timedelta(minutes=20),  # an older claim
        result=MetaResult("failed", 400, "x"),
        now=NOW,
    )

    assert outcome == "lost"
    assert fresh(db, row).status == "sending"


def test_two_runs_at_once_never_claim_the_same_row(
    db: Session, server_on: MetaSettings, pg_engine: Engine
) -> None:
    add_event(db, 4)
    maker = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False)
    first, second = maker(), maker()
    try:
        # The first run holds its row locks (no commit yet) while the second claims.
        locked = list(
            first.execute(
                select(MetaEvent.id)
                .where(MetaEvent.status == "pending")
                .order_by(MetaEvent.id)
                .limit(2)
                .with_for_update(skip_locked=True)
            ).scalars()
        )
        claimed = meta_delivery.claim_batch(second, now=NOW, limit=10)
        first.rollback()
    finally:
        first.close()
        second.close()

    claimed_ids = {row_id for row_id, _ in claimed}
    assert len(locked) == 2 and len(claimed_ids) == 2
    assert claimed_ids.isdisjoint(locked)


# --- switched off --------------------------------------------------------------------------
def test_nothing_is_sent_without_a_token(
    db: Session, server_on: MetaSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "META_CAPI_ACCESS_TOKEN", "")
    (row,) = add_event(db)
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW)

    assert report.skipped_reason == "no_token" and client.calls == []
    assert fresh(db, row).status == "pending"


@pytest.mark.parametrize("field", ["server_enabled", "enabled"])
def test_nothing_is_sent_when_switched_off(
    db: Session, server_on: MetaSettings, field: str
) -> None:
    setattr(server_on, field, False)
    db.commit()
    (row,) = add_event(db)
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW)

    assert report.skipped_reason == "server_events_off" and client.calls == []
    assert fresh(db, row).status == "pending"


def test_nothing_is_sent_without_settings(db: Session) -> None:
    add_event(db)
    client = FakeClient()

    report = deliver_pending(db, client=client, now=NOW)

    assert report.skipped_reason is not None and client.calls == []


# --- retention -------------------------------------------------------------------------------
def _context(db: Session, captured_at: datetime) -> MetaContext:
    from app.models.lead import Lead

    loc = make_location(db)
    lead = Lead(location_id=loc.id, phone="9876543210", source="homepage_form")
    db.add(lead)
    db.flush()
    ctx = MetaContext(
        lead_id=lead.id, client_ip="1.2.3.4", user_agent="UA", captured_at=captured_at
    )
    db.add(ctx)
    db.commit()
    return ctx


def test_housekeeping_clears_old_details_only(db: Session) -> None:
    old_ctx = _context(db, NOW - timedelta(days=31))
    (old_sent,) = add_event(
        db, event_id="lead-old", status="sent", created_at=NOW - timedelta(days=91)
    )
    (old_pending,) = add_event(
        db, event_id="lead-oldpending", created_at=NOW - timedelta(days=91)
    )
    (new_sent,) = add_event(
        db, event_id="lead-new", status="sent", created_at=NOW - timedelta(days=10)
    )

    meta_delivery.housekeeping(db, now=NOW)

    db.expire_all()
    ctx = db.get(MetaContext, old_ctx.id)
    assert ctx is not None and ctx.client_ip is None and ctx.user_agent is None
    assert fresh(db, old_sent).payload is None
    assert fresh(db, old_pending).payload is not None
    assert fresh(db, new_sent).payload is not None


def test_housekeeping_keeps_recent_context(db: Session) -> None:
    ctx = _context(db, NOW - timedelta(days=5))

    meta_delivery.housekeeping(db, now=NOW)

    db.expire_all()
    assert db.get(MetaContext, ctx.id).client_ip == "1.2.3.4"


def test_housekeeping_runs_from_the_job_at_3am_even_when_off(db: Session) -> None:
    (old_sent,) = add_event(
        db, event_id="lead-old", status="sent", created_at=NOW - timedelta(days=91)
    )

    deliver_pending(db, client=FakeClient(), now=NOW.replace(hour=3, minute=1))

    assert fresh(db, old_sent).payload is None
