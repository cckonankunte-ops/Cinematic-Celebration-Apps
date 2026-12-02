"""Payment channel: where a payment was received (real PostgreSQL).

Rules under test (spec payment-history R1, R4):
- a manually recorded payment must carry a channel; ``cashfree`` is not allowed
  by hand;
- cash method and cash channel go together, any other pairing is allowed;
- the channel is stored, audited, copied onto a void reversal, and also taken
  at booking creation when an advance is recorded;
- the backfill SQL gives cash payments channel ``cash`` and lets reversals copy
  their original, leaving everything else unspecified.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import CurrentUser
from app.models.booking_event import BookingEvent
from app.models.payment import Payment
from app.schemas.booking import AdminBookingCreate
from app.schemas.payment import PaymentCreate
from app.services import booking as booking_service
from app.services import payments as payments_service
from tests.factories import (
    future_date,
    make_booking,
    make_location,
    make_plan,
    make_slot,
    make_user,
)

pytestmark = pytest.mark.integration

_ORIGIN = {"Origin": "http://localhost:5173"}


def _admin(db: Session) -> CurrentUser:
    user = make_user(db, "admin", password="pw-123456", location_id=None)
    return CurrentUser(id=user.id, username=user.username, role="admin", location_id=None)


def _seed_booking(db: Session, *, total_paise: int = 400000):
    loc = make_location(db)
    plan = make_plan(db, loc.id)
    slot = make_slot(db, plan.id)
    booking = make_booking(
        db, location_id=loc.id, plan_id=plan.id, slot_id=slot.id, total_paise=total_paise
    )
    db.commit()
    return loc, plan, slot, booking


# --- Schema rules (T1, T2) ---------------------------------------------------
def test_channel_is_required() -> None:
    with pytest.raises(ValidationError):
        PaymentCreate(method="upi", amount_paise=1000)  # type: ignore[call-arg]


@pytest.mark.parametrize("bad", ["bitcoin", "cashfree", "", "CASH"])
def test_unknown_or_gateway_channel_is_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        PaymentCreate(method="upi", channel=bad, amount_paise=1000)  # type: ignore[arg-type]


def test_cash_method_needs_cash_channel() -> None:
    with pytest.raises(ValidationError):
        PaymentCreate(method="cash", channel="shop_qr", amount_paise=1000)


def test_cash_channel_needs_cash_method() -> None:
    with pytest.raises(ValidationError):
        PaymentCreate(method="upi", channel="cash", amount_paise=1000)


@pytest.mark.parametrize(
    ("method", "channel"),
    [
        ("cash", "cash"),
        ("upi", "shop_qr"),
        ("upi", "pos"),  # a POS machine can also take UPI
        ("card", "pos"),
        ("upi", "advance_qr"),
        ("other", "other"),
        ("card", "other"),
    ],
)
def test_valid_pairings_are_accepted(method: str, channel: str) -> None:
    PaymentCreate(method=method, channel=channel, amount_paise=1000)  # type: ignore[arg-type]


def test_api_rejects_a_payment_without_channel(client: TestClient, db: Session) -> None:
    _loc, _plan, _slot, booking = _seed_booking(db)
    admin = make_user(db, "admin", password="pw-123456", location_id=None)
    db.commit()
    login = client.post(
        "/api/v1/auth/login",
        json={"username": admin.username, "password": "pw-123456"},
        headers=_ORIGIN,
    )
    assert login.status_code == 200

    missing = client.post(
        f"/api/v1/admin/bookings/{booking.id}/payments",
        json={"method": "upi", "amount_paise": 50000},
        headers=_ORIGIN,
    )
    assert missing.status_code == 422

    gateway = client.post(
        f"/api/v1/admin/bookings/{booking.id}/payments",
        json={"method": "upi", "channel": "cashfree", "amount_paise": 50000},
        headers=_ORIGIN,
    )
    assert gateway.status_code == 422

    ok = client.post(
        f"/api/v1/admin/bookings/{booking.id}/payments",
        json={"method": "upi", "channel": "shop_qr", "amount_paise": 50000},
        headers=_ORIGIN,
    )
    assert ok.status_code == 201
    assert ok.json()["channel"] == "shop_qr"


# --- Stored and audited (T3) -------------------------------------------------
def test_recorded_payment_stores_channel_and_audits_it(db: Session) -> None:
    _loc, _plan, _slot, booking = _seed_booking(db)
    admin = _admin(db)

    payment = payments_service.record_payment(
        db,
        booking.id,
        PaymentCreate(method="card", channel="pos", amount_paise=75000),
        admin,
    )

    assert payment.channel == "pos"
    event = db.execute(
        select(BookingEvent).where(
            BookingEvent.booking_id == booking.id,
            BookingEvent.event_type == "payment_recorded",
        )
    ).scalar_one()
    assert event.new_value["channel"] == "pos"


def _seed_free_slot(db: Session):
    """A branch, plan and slot with NO booking on it yet."""
    loc = make_location(db)
    plan = make_plan(db, loc.id)
    slot = make_slot(db, plan.id)
    db.commit()
    return loc, plan, slot


# --- Advance at booking creation (T4) ---------------------------------------
def _create_request(loc_id: int, plan_id: int, slot_id: int, **advance) -> AdminBookingCreate:
    return AdminBookingCreate(
        location_id=loc_id,
        plan_id=plan_id,
        slot_id=slot_id,
        booking_date=future_date(),
        booking_name="Asha",
        phone="9876543210",
        people=2,
        special_decor=[],
        combos=[],
        **advance,
    )


def test_advance_amount_without_channel_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _create_request(1, 1, 1, advance_amount_paise=50000)


def test_advance_cash_channel_with_upi_method_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _create_request(
            1, 1, 1, advance_amount_paise=50000, advance_method="upi", advance_channel="cash"
        )


def test_advance_stores_channel_and_derives_the_method(db: Session) -> None:
    loc, plan, slot = _seed_free_slot(db)
    admin = _admin(db)

    booking = booking_service.create_admin_booking(
        db,
        _create_request(
            loc.id, plan.id, slot.id, advance_amount_paise=50000, advance_channel="shop_qr"
        ),
        admin,
    )

    payment = db.execute(select(Payment).where(Payment.booking_id == booking.id)).scalar_one()
    assert (payment.channel, payment.method) == ("shop_qr", "upi")
    event = db.execute(
        select(BookingEvent).where(
            BookingEvent.booking_id == booking.id,
            BookingEvent.event_type == "payment_recorded",
        )
    ).scalar_one()
    assert event.new_value["channel"] == "shop_qr"


def test_no_advance_means_no_payment_and_no_channel_needed(db: Session) -> None:
    loc, plan, slot = _seed_free_slot(db)
    admin = _admin(db)
    booking = booking_service.create_admin_booking(
        db, _create_request(loc.id, plan.id, slot.id), admin
    )
    assert db.execute(select(Payment).where(Payment.booking_id == booking.id)).first() is None


# --- Void keeps the channel (T5) and ledger invariants (T6) -------------------
def test_void_copies_the_channel_and_nets_to_zero(db: Session) -> None:
    _loc, _plan, _slot, booking = _seed_booking(db, total_paise=400000)
    admin = _admin(db)
    kept = payments_service.record_payment(
        db, booking.id, PaymentCreate(method="upi", channel="shop_qr", amount_paise=100000), admin
    )
    voided = payments_service.record_payment(
        db, booking.id, PaymentCreate(method="card", channel="pos", amount_paise=60000), admin
    )

    payments_service.void_payment(
        db, booking.id, voided.id, reason="wrong amount", actor=admin
    )

    rows = payments_service.list_payments(db, booking.id)
    reversal = next(r for r in rows if r.reverses_payment_id == voided.id)
    assert reversal.channel == "pos"
    pos_total = sum(r.amount_paise for r in rows if r.channel == "pos")
    assert pos_total == 0
    assert kept.channel == "shop_qr"

    derived = payments_service.derive_amounts_for_booking(db, booking)
    assert derived.amount_due_paise == booking.total_paise - sum(r.amount_paise for r in rows)
    assert derived.amount_paid_paise == 100000


# --- Database rules ----------------------------------------------------------
def test_database_rejects_an_unknown_channel(db: Session) -> None:
    _loc, _plan, _slot, booking = _seed_booking(db)
    db.add(Payment(booking_id=booking.id, method="upi", channel="bitcoin", amount_paise=100))
    with pytest.raises(IntegrityError):
        db.commit()


def test_database_rejects_cash_method_with_a_non_cash_channel(db: Session) -> None:
    _loc, _plan, _slot, booking = _seed_booking(db)
    db.add(Payment(booking_id=booking.id, method="cash", channel="shop_qr", amount_paise=100))
    with pytest.raises(IntegrityError):
        db.commit()


def test_database_allows_older_rows_with_no_channel(db: Session) -> None:
    _loc, _plan, _slot, booking = _seed_booking(db)
    db.add(Payment(booking_id=booking.id, method="cash", amount_paise=100))
    db.add(Payment(booking_id=booking.id, method="upi", amount_paise=100))
    db.commit()


# --- Backfill (T18) -----------------------------------------------------------
def _load_migration():
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "0027_add_payment_channel.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0027", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backfill_gives_cash_a_channel_and_reversals_copy_it(db: Session) -> None:
    _loc, _plan, _slot, booking = _seed_booking(db)
    cash = Payment(booking_id=booking.id, method="cash", amount_paise=30000)
    upi = Payment(booking_id=booking.id, method="upi", amount_paise=50000)
    db.add_all([cash, upi])
    db.flush()
    cash_reversal = Payment(
        booking_id=booking.id, method="cash", amount_paise=-30000, reverses_payment_id=cash.id
    )
    upi_reversal = Payment(
        booking_id=booking.id, method="upi", amount_paise=-50000, reverses_payment_id=upi.id
    )
    db.add_all([cash_reversal, upi_reversal])
    db.commit()
    before = [(p.id, p.amount_paise, p.method, p.booking_id) for p in (cash, upi)]

    for statement in _load_migration().BACKFILL_STATEMENTS:
        db.execute(text(statement))
    db.commit()
    db.expire_all()

    assert db.get(Payment, cash.id).channel == "cash"
    assert db.get(Payment, cash_reversal.id).channel == "cash"
    # Non-cash payments stay "not specified"; their reversal copies that too.
    assert db.get(Payment, upi.id).channel is None
    assert db.get(Payment, upi_reversal.id).channel is None
    # Nothing else changed.
    after = [
        (p.id, p.amount_paise, p.method, p.booking_id)
        for p in (db.get(Payment, cash.id), db.get(Payment, upi.id))
    ]
    assert after == before


def test_migration_module_declares_the_next_revision() -> None:
    module = _load_migration()
    assert (module.revision, module.down_revision) == ("0027", "0026")
