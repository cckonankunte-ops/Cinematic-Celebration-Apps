"""Meta server events, part 2: database rules (real PostgreSQL).

The unique (event_name, event_id) constraint is what stops an event being counted
twice; these tests pin it and the other rules that protect the data. The harness
builds tables from the models; the migration itself is checked by the upgrade /
downgrade / upgrade run.
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.models.meta_event import MetaContext, MetaEvent
from app.models.meta_settings import MetaSettings
from tests.factories import make_booking, make_location, make_plan, make_slot

pytestmark = pytest.mark.integration


def _booking(db: Session):
    loc = make_location(db)
    plan = make_plan(db, loc.id)
    slot = make_slot(db, plan.id)
    booking = make_booking(db, location_id=loc.id, plan_id=plan.id, slot_id=slot.id)
    db.commit()
    return booking


def _lead(db: Session, phone: str = "9876543210") -> Lead:
    loc = make_location(db)
    lead = Lead(location_id=loc.id, phone=phone, source="website", channel="direct")
    db.add(lead)
    db.commit()
    return lead


def _event(**overrides) -> MetaEvent:
    values = {
        "event_name": "Lead",
        "event_id": "lead-abc",
        "event_time": datetime.now(UTC),
        "payload": {"event_name": "Lead"},
    }
    values.update(overrides)
    return MetaEvent(**values)


# --- the duplicate guard ------------------------------------------------------------
def test_the_same_event_cannot_be_queued_twice(db: Session) -> None:
    db.add(_event())
    db.commit()

    db.add(_event())
    with pytest.raises(IntegrityError):
        db.commit()


def test_the_same_id_under_another_event_name_is_separate(db: Session) -> None:
    db.add(_event(event_name="Lead", event_id="x-1"))
    db.add(_event(event_name="Purchase", event_id="x-1"))
    db.commit()
    assert db.query(MetaEvent).count() == 2


def test_a_new_event_starts_waiting_with_no_attempts(db: Session) -> None:
    db.add(_event())
    db.commit()
    row = db.query(MetaEvent).one()
    db.refresh(row)
    assert (row.status, row.attempt_count) == ("pending", 0)
    assert row.next_attempt_at is not None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event_name", "BookingConfirmed"),
        ("status", "queued"),
        ("attempt_count", -1),
        ("last_error", "x" * 2001),
    ],
)
def test_an_event_rejects_invalid_values(db: Session, field: str, value) -> None:
    db.add(_event(**{field: value}))
    with pytest.raises(IntegrityError):
        db.commit()


def test_deleting_a_booking_keeps_its_sent_event_record(db: Session) -> None:
    booking = _booking(db)
    db.add(_event(event_name="Purchase", event_id="purchase-t", booking_id=booking.id))
    db.commit()

    db.delete(booking)
    db.commit()

    row = db.query(MetaEvent).one()
    assert row.booking_id is None


# --- lead event ids -------------------------------------------------------------------
def test_two_leads_cannot_share_a_lead_event_id(db: Session) -> None:
    first = _lead(db, "9876543210")
    second = _lead(db, "9876543211")
    first.meta_lead_event_id = "lead-same"
    db.commit()

    second.meta_lead_event_id = "lead-same"
    with pytest.raises(IntegrityError):
        db.commit()


def test_many_leads_can_have_no_lead_event_id(db: Session) -> None:
    _lead(db, "9876543210")
    _lead(db, "9876543211")
    assert db.query(Lead).filter(Lead.meta_lead_event_id.is_(None)).count() == 2


# --- matching details --------------------------------------------------------------------
def test_a_context_belongs_to_exactly_one_lead_or_booking(db: Session) -> None:
    booking = _booking(db)
    lead = _lead(db)

    db.add(MetaContext())  # neither
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    db.add(MetaContext(lead_id=lead.id, booking_id=booking.id))  # both
    with pytest.raises(IntegrityError):
        db.commit()


def test_a_booking_has_at_most_one_context(db: Session) -> None:
    booking = _booking(db)
    db.add(MetaContext(booking_id=booking.id))
    db.commit()

    db.add(MetaContext(booking_id=booking.id))
    with pytest.raises(IntegrityError):
        db.commit()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("fbp", "not-a-cookie"),
        ("fbc", "fb.1.abc"),
        ("user_agent", "u" * 501),
        ("source_url", "https://x/" + "a" * 500),
        ("client_ip", "1" * 65),
    ],
)
def test_a_context_rejects_bad_values(db: Session, field: str, value: str) -> None:
    booking = _booking(db)
    db.add(MetaContext(booking_id=booking.id, **{field: value}))
    with pytest.raises(IntegrityError):
        db.commit()


def test_valid_meta_cookies_are_accepted(db: Session) -> None:
    booking = _booking(db)
    db.add(
        MetaContext(
            booking_id=booking.id,
            fbp="fb.1.1558571054389.1098115397",
            fbc="fb.1.1554763741205.AbCdEfGh_IjKl-MnOp",
            client_ip="2401:4900:1c2a:abcd::1",
        )
    )
    db.commit()
    assert db.query(MetaContext).count() == 1


def test_deleting_a_booking_removes_its_context(db: Session) -> None:
    booking = _booking(db)
    db.add(MetaContext(booking_id=booking.id))
    db.commit()

    db.delete(booking)
    db.commit()

    assert db.query(MetaContext).count() == 0


# --- settings ---------------------------------------------------------------------------
def test_server_events_default_to_off(db: Session) -> None:
    db.add(MetaSettings(id=1, enabled=False))
    db.commit()
    row = db.get(MetaSettings, 1)
    db.refresh(row)
    assert row.server_enabled is False and row.test_event_code is None


@pytest.mark.parametrize("bad", ["TEST 123", "x" * 65, "<script>", ""])
def test_a_bad_test_event_code_is_rejected(db: Session, bad: str) -> None:
    db.add(MetaSettings(id=1, enabled=False, test_event_code=bad))
    with pytest.raises(IntegrityError):
        db.commit()


def test_the_migration_follows_the_pixel_migration() -> None:
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "0030_add_meta_server_events.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0030", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (module.revision, module.down_revision) == ("0030", "0029")
