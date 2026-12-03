"""Database rules for online payments (real PostgreSQL).

Spec cashfree-payments, task 3. Checks the constraints that protect money:
one ledger row per gateway payment, one handled record per gateway event,
unique and sane payment orders, and the booking audit types the gateway writes.
The harness builds tables from the models (create_all), so this verifies the
model-level constraints; the migration itself is exercised by the
upgrade / downgrade / upgrade run.
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.booking_event import BookingEvent
from app.models.payment import Payment
from app.models.payment_order import PaymentOrder, PaymentWebhookEvent
from tests.factories import make_booking, make_location, make_plan, make_slot

pytestmark = pytest.mark.integration


def _booking(db: Session):
    loc = make_location(db)
    plan = make_plan(db, loc.id)
    slot = make_slot(db, plan.id)
    booking = make_booking(db, location_id=loc.id, plan_id=plan.id, slot_id=slot.id)
    db.commit()
    return booking


def _order(booking_id: int, **overrides) -> PaymentOrder:
    values = {
        "booking_id": booking_id,
        "provider": "cashfree",
        "account_key": "main",
        "provider_order_id": f"CC-{booking_id}-1",
        "amount_paise": 50000,
        "status": "active",
        "attempt": 1,
        "expires_at": datetime.now(UTC) + timedelta(minutes=15),
    }
    values.update(overrides)
    return PaymentOrder(**values)


# --- bookings ---------------------------------------------------------------------
def test_a_booking_defaults_to_manual_with_no_hold_time(db: Session) -> None:
    booking = _booking(db)
    db.refresh(booking)
    assert booking.payment_mode == "manual"
    assert booking.hold_expires_at is None


def test_the_payment_mode_must_be_manual_or_gateway(db: Session) -> None:
    booking = _booking(db)
    booking.payment_mode = "gateway"
    db.commit()  # allowed

    booking.payment_mode = "crypto"
    with pytest.raises(IntegrityError):
        db.commit()


# --- payment orders --------------------------------------------------------------
def test_a_payment_order_is_stored_with_its_account(db: Session) -> None:
    booking = _booking(db)
    db.add(_order(booking.id, account_key="second"))
    db.commit()
    stored = db.query(PaymentOrder).one()
    assert (stored.provider, stored.account_key, stored.status) == ("cashfree", "second", "active")


def test_two_orders_cannot_share_an_order_id(db: Session) -> None:
    first = _booking(db)
    second = _booking(db)
    db.add(_order(first.id, provider_order_id="SAME-1"))
    db.commit()
    db.add(_order(second.id, provider_order_id="SAME-1"))
    with pytest.raises(IntegrityError):
        db.commit()


def test_a_booking_has_one_order_per_attempt(db: Session) -> None:
    booking = _booking(db)
    db.add(_order(booking.id, provider_order_id="A-1", attempt=1))
    db.add(_order(booking.id, provider_order_id="A-2", attempt=2))
    db.commit()  # retries are fine

    db.add(_order(booking.id, provider_order_id="A-3", attempt=2))
    with pytest.raises(IntegrityError):
        db.commit()


@pytest.mark.parametrize(
    ("field", "value"),
    [("amount_paise", 0), ("amount_paise", -100), ("status", "refunded"), ("attempt", 0)],
)
def test_a_payment_order_rejects_invalid_values(db: Session, field: str, value) -> None:
    booking = _booking(db)
    db.add(_order(booking.id, **{field: value}))
    with pytest.raises(IntegrityError):
        db.commit()


def test_deleting_a_booking_removes_its_orders(db: Session) -> None:
    booking = _booking(db)
    db.add(_order(booking.id))
    db.commit()
    db.delete(booking)
    db.commit()
    assert db.query(PaymentOrder).count() == 0


# --- one ledger row per gateway payment (T9, T38) ----------------------------------
def _gateway_payment(booking_id: int, account: str, ref: str) -> Payment:
    return Payment(
        booking_id=booking_id,
        method="upi",
        channel="cashfree",
        amount_paise=50000,
        provider="cashfree",
        provider_account=account,
        provider_ref=ref,
    )


def test_the_same_gateway_payment_cannot_be_recorded_twice(db: Session) -> None:
    booking = _booking(db)
    db.add(_gateway_payment(booking.id, "main", "1481539663764191744"))
    db.commit()

    db.add(_gateway_payment(booking.id, "main", "1481539663764191744"))
    with pytest.raises(IntegrityError):
        db.commit()


def test_the_same_payment_id_under_another_account_is_not_a_clash(db: Session) -> None:
    booking = _booking(db)
    db.add(_gateway_payment(booking.id, "main", "555"))
    db.add(_gateway_payment(booking.id, "second", "555"))
    db.commit()
    assert db.query(Payment).count() == 2


def test_manual_payments_without_a_reference_never_clash(db: Session) -> None:
    booking = _booking(db)
    for _ in range(3):
        db.add(Payment(booking_id=booking.id, method="upi", channel="shop_qr", amount_paise=100))
    db.commit()
    assert db.query(Payment).count() == 3


# --- processed gateway events (T8, T9) --------------------------------------------------
def test_a_gateway_event_can_only_be_recorded_once(db: Session) -> None:
    key = "PAYMENT_SUCCESS_WEBHOOK:1481539663764191744:SUCCESS"
    db.add(PaymentWebhookEvent(provider="cashfree", account_key="main", event_key=key,
                               outcome="applied"))
    db.commit()

    db.add(PaymentWebhookEvent(provider="cashfree", account_key="main", event_key=key,
                               outcome="duplicate"))
    with pytest.raises(IntegrityError):
        db.commit()


def test_the_same_event_key_under_another_account_is_separate(db: Session) -> None:
    key = "PAYMENT_SUCCESS_WEBHOOK:1:SUCCESS"
    db.add(PaymentWebhookEvent(provider="cashfree", account_key="main", event_key=key,
                               outcome="applied"))
    db.add(PaymentWebhookEvent(provider="cashfree", account_key="second", event_key=key,
                               outcome="applied"))
    db.commit()
    assert db.query(PaymentWebhookEvent).count() == 2


# --- audit events ------------------------------------------------------------------------
@pytest.mark.parametrize("event_type", ["payment_failed", "payment_needs_refund"])
def test_the_gateway_audit_event_types_are_allowed(db: Session, event_type: str) -> None:
    booking = _booking(db)
    db.add(BookingEvent(booking_id=booking.id, event_type=event_type, new_value={"x": 1}))
    db.commit()
    assert db.query(BookingEvent).filter_by(event_type=event_type).count() == 1


def test_an_unknown_audit_event_type_is_still_rejected(db: Session) -> None:
    booking = _booking(db)
    db.add(BookingEvent(booking_id=booking.id, event_type="teleported"))
    with pytest.raises(IntegrityError):
        db.commit()


# --- migration module ----------------------------------------------------------------------
def test_the_migration_follows_the_payment_channel_migration() -> None:
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "0028_add_cashfree_payments.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0028", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (module.revision, module.down_revision) == ("0028", "0027")
