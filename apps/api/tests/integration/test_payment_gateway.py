"""Online payment rules (real PostgreSQL, fake gateway).

Spec cashfree-payments, task 6. The gateway is replaced by ``FakeProvider``; every
money rule (amount, ledger, accept, duplicates, late payments, expiry) runs against
the real database.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, time, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import (
    GatewayRejectedError,
    GatewayUnavailableError,
    ValidationFailedError,
    WebhookSignatureError,
)
from app.core.payment_config import load_payment_config
from app.integrations.payments import (
    GatewayPayment,
    OrderRequest,
    OrderResult,
    OrderStatus,
    WebhookEvent,
)
from app.models.booking import Booking
from app.models.booking_event import BookingEvent
from app.models.payment import Payment
from app.models.payment_order import PaymentOrder, PaymentWebhookEvent
from app.services import payment_gateway as pg
from app.services import payments as payments_service
from tests.factories import make_booking, make_location, make_plan, make_slot

pytestmark = pytest.mark.integration

ACCOUNT = "main"


# --- fakes ---------------------------------------------------------------------------
class FakeProvider:
    """Stands in for Cashfree. ``orders`` is what the gateway 'knows'."""

    name = "cashfree"
    checkout_mode = "sandbox"

    def __init__(self) -> None:
        self.orders: dict[str, OrderStatus] = {}
        self.created: list[OrderRequest] = []
        self.down = False
        self.rejected_orders: set[str] = set()  # lookups the gateway refuses (4xx)
        self.event: WebhookEvent | None = None
        self.bad_signature = False

    def create_order(self, request: OrderRequest) -> OrderResult:
        if self.down:
            raise GatewayUnavailableError("down")
        self.created.append(request)
        self.orders[request.provider_order_id] = OrderStatus(request.provider_order_id, "active")
        return OrderResult(
            provider_order_id=request.provider_order_id,
            cf_order_id=f"cf-{request.provider_order_id}",
            payment_session_id="session_x",
        )

    def get_order(self, provider_order_id: str) -> OrderStatus:
        if self.down:
            raise GatewayUnavailableError("down")
        if provider_order_id in self.rejected_orders:
            raise GatewayRejectedError("Cashfree rejected the request (order_not_found).")
        return self.orders.get(provider_order_id, OrderStatus(provider_order_id, "unknown"))

    def verify_webhook(self, raw_body: bytes, headers) -> WebhookEvent:
        if self.bad_signature:
            raise WebhookSignatureError("bad")
        assert self.event is not None
        return self.event


def gw_payment(ref: str = "p1", status: str = "success", amount: int = 50000) -> GatewayPayment:
    return GatewayPayment(
        provider_ref=ref,
        status=status,  # type: ignore[arg-type]
        amount_paise=amount,
        currency="INR",
        method="upi",
        paid_at=datetime.now(UTC),
    )


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    return install_fake_gateway(monkeypatch)


def install_fake_gateway(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    """Replace Cashfree with a ``FakeProvider`` (shared with other test modules)."""
    provider = FakeProvider()
    config = load_payment_config(
        {
            f"PAYMENT_ACCOUNT_{ACCOUNT.upper()}_PROVIDER": "cashfree",
            f"PAYMENT_ACCOUNT_{ACCOUNT.upper()}_ENV": "sandbox",
            f"PAYMENT_ACCOUNT_{ACCOUNT.upper()}_APP_ID": "app",
            f"PAYMENT_ACCOUNT_{ACCOUNT.upper()}_SECRET_KEY": "secret",
            "PAYMENT_DEFAULT_ACCOUNT": ACCOUNT,
        }
    )
    monkeypatch.setattr(pg, "get_payment_provider", lambda *a, **k: provider)
    monkeypatch.setattr(pg, "get_payment_config", lambda: config)
    monkeypatch.setattr(settings, "PUBLIC_SITE_URL", "https://site.example.com")
    monkeypatch.setattr(settings, "PUBLIC_API_URL", "https://api.example.com")
    return provider


# --- helpers -------------------------------------------------------------------------
def gateway_booking(
    db: Session,
    *,
    advance: int = 50000,
    total: int = 400000,
    hold_minutes: int = 15,
    status: str = "pending",
) -> Booking:
    loc = make_location(db)
    plan = make_plan(db, loc.id)
    slot = make_slot(db, plan.id)
    booking = make_booking(
        db,
        location_id=loc.id,
        plan_id=plan.id,
        slot_id=slot.id,
        status=status,
        total_paise=total,
        advance_paise=advance,
    )
    booking.payment_mode = "gateway"
    booking.hold_expires_at = datetime.now(UTC) + timedelta(minutes=hold_minutes)
    db.commit()
    return booking


def order_for(db: Session, booking: Booking, *, attempt: int = 1, amount: int | None = None):
    order = PaymentOrder(
        booking_id=booking.id,
        provider="cashfree",
        account_key=ACCOUNT,
        provider_order_id=f"{booking.booking_reference}-{attempt}",
        payment_session_id="session_x",
        amount_paise=amount or booking.advance_paise,
        status="active",
        attempt=attempt,
        expires_at=datetime.now(UTC) + timedelta(minutes=15),
    )
    db.add(order)
    db.commit()
    return order


def events(db: Session, booking_id: int, kind: str) -> int:
    return len(
        db.execute(
            select(BookingEvent).where(
                BookingEvent.booking_id == booking_id, BookingEvent.event_type == kind
            )
        ).all()
    )


def ledger(db: Session, booking_id: int) -> int:
    return len(db.execute(select(Payment).where(Payment.booking_id == booking_id)).all())


def fire(fake: FakeProvider, order: PaymentOrder, kind: str, payment: GatewayPayment):
    fake.event = WebhookEvent(
        event_key=f"{kind}:{payment.provider_ref}:{payment.status}",
        kind=kind,  # type: ignore[arg-type]
        provider_order_id=order.provider_order_id,
        payment=payment,
    )
    return json.dumps({}).encode()


def settle(fake: FakeProvider, order: PaymentOrder, *payments: GatewayPayment) -> None:
    fake.orders[order.provider_order_id] = OrderStatus(
        order.provider_order_id, "paid", tuple(payments)
    )


# --- T3: the amount ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("total", "advance", "expected"),
    [
        (400000, 100000, 100000),  # the branch advance
        (400000, 20000, 50000),  # raised to the Rs 500 floor
        (30000, 100000, 30000),  # never more than the total
        (0, 100000, 0),  # nothing to pay
    ],
)
def test_the_online_amount(total: int, advance: int, expected: int) -> None:
    assert pg.online_advance_paise(total, advance) == expected


# --- confirm / webhook ------------------------------------------------------------------
def test_a_confirmed_payment_is_recorded_and_accepts_the_booking(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())
    body = fire(fake, order, "success", gw_payment())

    result = pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})

    db.refresh(booking)
    db.refresh(order)
    assert result.accepted_now and booking.status == "accepted" and order.status == "paid"
    assert payments_service.amount_paid_paise(db, booking.id) == 50000
    row = db.execute(select(Payment)).scalar_one()
    assert (row.channel, row.provider_account, row.provider_ref) == ("cashfree", ACCOUNT, "p1")
    assert events(db, booking.id, "payment_recorded") == 1
    assert events(db, booking.id, "accepted") == 1


def test_the_same_webhook_twice_changes_nothing(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())
    body = fire(fake, order, "success", gw_payment())

    pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})
    second = pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})

    assert second.outcome == "duplicate"
    assert ledger(db, booking.id) == 1
    assert events(db, booking.id, "accepted") == 1
    assert db.query(PaymentWebhookEvent).count() == 1


def test_a_new_event_for_the_same_payment_does_not_double_record(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())
    body = fire(fake, order, "success", gw_payment())
    pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})

    # Same payment arrives through reconcile as well.
    outcome = pg.confirm_paid(db, order=order, payment=gw_payment())

    assert outcome.status == "duplicate"
    assert ledger(db, booking.id) == 1


def test_a_success_the_gateway_does_not_confirm_is_retried(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    body = fire(fake, order, "success", gw_payment())  # gateway still says active

    with pytest.raises(GatewayUnavailableError):
        pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})
    db.rollback()

    db.refresh(booking)
    assert booking.status == "pending"
    assert ledger(db, booking.id) == 0
    assert db.query(PaymentWebhookEvent).count() == 0  # so the retry is not a duplicate


def test_the_amount_comes_from_the_gateway_not_the_webhook(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment(amount=50000))
    body = fire(fake, order, "success", gw_payment(amount=999999))  # forged amount

    pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})

    assert payments_service.amount_paid_paise(db, booking.id) == 50000


def test_a_bad_signature_is_rejected(db: Session, fake) -> None:
    fake.bad_signature = True
    with pytest.raises(WebhookSignatureError):
        pg.handle_webhook(db, account_key=ACCOUNT, raw_body=b"{}", headers={})


def test_an_unknown_order_is_acknowledged_and_ignored(db: Session, fake) -> None:
    fake.event = WebhookEvent(
        event_key="k", kind="success", provider_order_id="NOPE-1", payment=gw_payment()
    )
    result = pg.handle_webhook(db, account_key=ACCOUNT, raw_body=b"{}", headers={})
    assert result.outcome == "unknown_order"
    assert db.query(Payment).count() == 0


def test_an_ignored_event_does_nothing(db: Session, fake) -> None:
    fake.event = WebhookEvent(event_key="k", kind="ignored")
    assert pg.handle_webhook(db, account_key=ACCOUNT, raw_body=b"{}", headers={}).outcome == (
        "ignored"
    )


def test_a_payment_below_the_advance_leaves_the_booking_pending(db: Session, fake) -> None:
    booking = gateway_booking(db, advance=100000)
    order = order_for(db, booking, amount=100000)
    settle(fake, order, gw_payment(amount=50000))
    body = fire(fake, order, "success", gw_payment(amount=50000))

    result = pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})

    db.refresh(booking)
    assert result.outcome == "underpaid" and booking.status == "pending"
    assert payments_service.amount_paid_paise(db, booking.id) == 50000
    assert events(db, booking.id, "payment_recorded") == 1


# --- failures ------------------------------------------------------------------------------
def test_a_failed_attempt_is_noted_and_the_booking_stays_pending(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    body = fire(fake, order, "failed", gw_payment(status="failed"))

    pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})

    db.refresh(booking)
    db.refresh(order)
    assert booking.status == "pending" and order.status == "failed"
    assert events(db, booking.id, "payment_failed") == 1
    assert ledger(db, booking.id) == 0


def test_a_late_failure_never_disturbs_a_paid_booking(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())
    pg.handle_webhook(
        db, account_key=ACCOUNT, raw_body=fire(fake, order, "success", gw_payment()), headers={}
    )

    pg.handle_webhook(
        db,
        account_key=ACCOUNT,
        raw_body=fire(fake, order, "failed", gw_payment("p2", "failed")),
        headers={},
    )

    db.refresh(booking)
    db.refresh(order)
    assert booking.status == "accepted" and order.status == "paid"
    assert events(db, booking.id, "payment_failed") == 0


# --- late and extra money (T23, T24) ---------------------------------------------------------
def _expired_with_window(db: Session) -> Booking:
    booking = gateway_booking(db, status="expired")
    booking.start_time = time(11, 0)
    booking.duration_minutes = 120
    db.commit()
    return booking


def test_a_late_payment_reinstates_an_expired_booking_when_the_slot_is_free(
    db: Session, fake
) -> None:
    booking = _expired_with_window(db)
    order = order_for(db, booking)

    outcome = pg.confirm_paid(db, order=order, payment=gw_payment())
    db.commit()

    db.refresh(booking)
    assert outcome.status == "reinstated" and booking.status == "accepted"
    assert events(db, booking.id, "accepted") == 1


def test_a_late_payment_for_a_taken_slot_is_kept_and_flagged(db: Session, fake) -> None:
    booking = _expired_with_window(db)
    rival = make_booking(
        db,
        location_id=booking.location_id,
        plan_id=booking.plan_id,
        slot_id=booking.slot_id,
        status="accepted",
        booking_date=booking.booking_date,
    )
    rival.start_time = time(11, 0)
    rival.duration_minutes = 120
    db.commit()
    order = order_for(db, booking)

    outcome = pg.confirm_paid(db, order=order, payment=gw_payment())
    db.commit()

    db.refresh(booking)
    assert outcome.status == "needs_refund" and booking.status == "expired"
    assert payments_service.amount_paid_paise(db, booking.id) == 50000
    assert events(db, booking.id, "payment_needs_refund") == 1


def test_money_for_a_rejected_booking_is_flagged_for_refund(db: Session, fake) -> None:
    booking = gateway_booking(db, status="rejected")
    order = order_for(db, booking)

    outcome = pg.confirm_paid(db, order=order, payment=gw_payment())
    db.commit()

    assert outcome.status == "needs_refund"
    assert ledger(db, booking.id) == 1
    assert events(db, booking.id, "payment_needs_refund") == 1


def test_a_second_payment_on_a_paid_booking_is_flagged(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    pg.confirm_paid(db, order=order, payment=gw_payment("p1"))
    outcome = pg.confirm_paid(db, order=order, payment=gw_payment("p2"))
    db.commit()

    assert outcome.status == "needs_refund"
    assert ledger(db, booking.id) == 2
    assert events(db, booking.id, "payment_needs_refund") == 1


# --- starting a payment (T15) ----------------------------------------------------------------
def test_start_checkout_creates_an_order_with_the_server_amount(db: Session, fake) -> None:
    booking = gateway_booking(db, advance=70000)

    info = pg.start_checkout(db, booking.id)

    order = db.execute(select(PaymentOrder)).scalar_one()
    assert info.amount_paise == 70000 == order.amount_paise
    assert order.provider_order_id == f"{booking.booking_reference}-1"
    sent = fake.created[0]
    assert sent.notify_url.endswith(f"/api/v1/webhooks/cashfree/{ACCOUNT}")
    assert sent.return_url.startswith("https://site.example.com/booking-status")


def test_start_checkout_resumes_an_open_order(db: Session, fake) -> None:
    booking = gateway_booking(db)
    first = pg.start_checkout(db, booking.id)
    second = pg.start_checkout(db, booking.id)

    assert first.provider_order_id == second.provider_order_id
    assert len(fake.created) == 1


def test_a_retry_after_failure_uses_a_new_order_id(db: Session, fake) -> None:
    booking = gateway_booking(db)
    pg.start_checkout(db, booking.id)
    order = db.execute(select(PaymentOrder)).scalar_one()
    order.status = "failed"
    db.commit()

    info = pg.start_checkout(db, booking.id)

    assert info.attempt == 2 and info.provider_order_id == f"{booking.booking_reference}-2"
    assert db.query(PaymentOrder).count() == 2


def test_start_checkout_refuses_when_the_hold_has_ended(db: Session, fake) -> None:
    booking = gateway_booking(db, hold_minutes=-1)
    with pytest.raises(ValidationFailedError):
        pg.start_checkout(db, booking.id)


def test_start_checkout_refuses_a_booking_that_is_not_pending(db: Session, fake) -> None:
    booking = gateway_booking(db, status="accepted")
    with pytest.raises(ValidationFailedError):
        pg.start_checkout(db, booking.id)


def test_a_gateway_outage_changes_nothing(db: Session, fake) -> None:
    booking = gateway_booking(db)
    held_until = booking.hold_expires_at
    fake.down = True

    with pytest.raises(GatewayUnavailableError):
        pg.start_checkout(db, booking.id)
    db.rollback()

    db.refresh(booking)
    assert db.query(PaymentOrder).count() == 0
    assert booking.hold_expires_at == held_until


def test_a_retry_cannot_stretch_the_hold_past_the_ceiling(db: Session, fake) -> None:
    booking = gateway_booking(db, hold_minutes=1)
    booking.created_at = datetime.now(UTC) - timedelta(minutes=2 * settings.GATEWAY_HOLD_MINUTES)
    db.commit()
    with pytest.raises(ValidationFailedError):
        pg.start_checkout(db, booking.id)


# --- expiry (T17-T22) ----------------------------------------------------------------------------
def _overdue(db: Session, **kwargs) -> Booking:
    booking = gateway_booking(db, **kwargs)
    booking.hold_expires_at = datetime.now(UTC) - timedelta(
        minutes=settings.GATEWAY_GRACE_MINUTES + 1
    )
    db.commit()
    return booking


def test_an_unpaid_booking_is_expired_after_hold_and_grace(db: Session, fake) -> None:
    booking = _overdue(db)
    order_for(db, booking)

    report = pg.reconcile_before_expiry(db)

    db.refresh(booking)
    assert report.expired == [booking.id] and booking.status == "expired"
    assert events(db, booking.id, "expired") == 1


def test_a_booking_still_inside_the_grace_period_is_left_alone(db: Session, fake) -> None:
    booking = gateway_booking(db, hold_minutes=-1)  # hold over, grace not yet
    order_for(db, booking)
    report = pg.reconcile_before_expiry(db)
    db.refresh(booking)
    assert report.expired == [] and booking.status == "pending"


def test_a_payment_found_at_expiry_accepts_the_booking(db: Session, fake) -> None:
    booking = _overdue(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())

    report = pg.reconcile_before_expiry(db)

    db.refresh(booking)
    assert report.accepted == [booking.id] and booking.status == "accepted"
    assert ledger(db, booking.id) == 1


def test_a_payment_still_in_flight_blocks_expiry(db: Session, fake) -> None:
    booking = _overdue(db)
    order = order_for(db, booking)
    fake.orders[order.provider_order_id] = OrderStatus(
        order.provider_order_id, "expired", (gw_payment(status="pending"),)
    )

    report = pg.reconcile_before_expiry(db)

    db.refresh(booking)
    assert report.skipped == [booking.id] and booking.status == "pending"


def test_an_unreachable_gateway_never_expires_a_booking(db: Session, fake) -> None:
    booking = _overdue(db)
    order_for(db, booking)
    fake.down = True

    report = pg.reconcile_before_expiry(db)

    db.refresh(booking)
    assert report.skipped == [booking.id] and booking.status == "pending"


def test_a_booking_with_money_recorded_is_never_auto_expired(db: Session, fake) -> None:
    booking = _overdue(db, advance=100000)
    order = order_for(db, booking, amount=100000)
    pg.confirm_paid(db, order=order, payment=gw_payment(amount=50000))  # underpaid
    db.commit()

    report = pg.reconcile_before_expiry(db)

    db.refresh(booking)
    assert report.skipped == [booking.id] and booking.status == "pending"


def test_expiry_is_idempotent(db: Session, fake) -> None:
    booking = _overdue(db)
    order_for(db, booking)
    pg.reconcile_before_expiry(db)
    second = pg.reconcile_before_expiry(db)
    assert second.expired == [] and events(db, booking.id, "expired") == 1


def test_the_manual_expiry_job_ignores_gateway_bookings(db: Session, fake) -> None:
    from app.services.booking import expire_pending_bookings

    booking = gateway_booking(db)
    booking.created_at = datetime.now(UTC) - timedelta(days=1)
    db.commit()

    assert expire_pending_bookings(db) == 0
    db.refresh(booking)
    assert booking.status == "pending"


# --- admin: refund flag ----------------------------------------------------------------------
def test_the_refund_flag_shows_until_the_payment_is_voided(db: Session, fake) -> None:
    booking = gateway_booking(db, status="rejected")
    order = order_for(db, booking)
    pg.confirm_paid(db, order=order, payment=gw_payment())
    db.commit()

    paid = payments_service.amount_paid_paise(db, booking.id)
    assert payments_service.needs_refund(db, booking, paid) is True

    # Once refunded and voided the ledger nets to zero and the flag clears.
    assert payments_service.needs_refund(db, booking, 0) is False


def test_an_ordinary_booking_is_never_flagged(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    pg.confirm_paid(db, order=order, payment=gw_payment())
    db.commit()
    paid = payments_service.amount_paid_paise(db, booking.id)
    assert payments_service.needs_refund(db, booking, paid) is False


# --- order expiry sent to the gateway ----------------------------------------------------------
def test_the_gateway_order_stays_open_at_least_its_minimum(db: Session, fake) -> None:
    booking = gateway_booking(db, hold_minutes=5)  # a short slot hold

    info = pg.start_checkout(db, booking.id)

    sent = fake.created[0].expires_at
    assert sent is not None
    assert sent - datetime.now(UTC) >= timedelta(minutes=pg.GATEWAY_MIN_ORDER_EXPIRY_MINUTES - 1)
    db.refresh(booking)
    order = db.execute(select(PaymentOrder)).scalar_one()
    assert order.expires_at == sent
    # The customer's countdown is the slot hold, not the longer order expiry.
    assert info.expires_at == booking.hold_expires_at
    assert booking.hold_expires_at - datetime.now(UTC) <= timedelta(minutes=6)


def test_a_booking_is_not_released_while_its_order_is_still_open(db: Session, fake) -> None:
    booking = _overdue(db)
    order = order_for(db, booking)
    fake.orders[order.provider_order_id] = OrderStatus(order.provider_order_id, "active")

    report = pg.reconcile_before_expiry(db)

    db.refresh(booking)
    assert report.skipped == [booking.id] and booking.status == "pending"


# --- giving up a held booking ------------------------------------------------------------------
def test_an_unpaid_hold_can_be_released(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)

    outcome = pg.release_booking(db, booking.id)

    db.refresh(booking)
    db.refresh(order)
    assert outcome.status == "released"
    assert booking.status == "cancelled" and order.status == "expired"
    assert events(db, booking.id, "cancelled") == 1
    assert pg.release_booking(db, booking.id).status == "already_released"
    assert events(db, booking.id, "cancelled") == 1  # not written twice


def test_a_hold_with_a_payment_under_way_is_not_released(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    fake.orders[order.provider_order_id] = OrderStatus(
        order.provider_order_id, "active", (gw_payment(status="pending"),)
    )

    outcome = pg.release_booking(db, booking.id)

    db.refresh(booking)
    assert outcome.status == "in_progress" and booking.status == "pending"


def test_a_hold_the_gateway_shows_as_paid_is_confirmed_not_released(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())

    outcome = pg.release_booking(db, booking.id)

    db.refresh(booking)
    assert (outcome.status, outcome.accepted_now) == ("paid", True)
    assert booking.status == "accepted" and ledger(db, booking.id) == 1


def test_an_unreachable_gateway_never_releases_a_hold(db: Session, fake) -> None:
    booking = gateway_booking(db)
    order_for(db, booking)
    fake.down = True

    outcome = pg.release_booking(db, booking.id)

    db.refresh(booking)
    assert outcome.status == "unavailable" and booking.status == "pending"


def test_a_hold_with_money_recorded_is_not_released(db: Session, fake) -> None:
    booking = gateway_booking(db, advance=100000)
    order = order_for(db, booking, amount=100000)
    pg.confirm_paid(db, order=order, payment=gw_payment(amount=50000))  # part payment
    db.commit()

    outcome = pg.release_booking(db, booking.id)

    db.refresh(booking)
    assert outcome.status == "money_recorded" and booking.status == "pending"


def test_a_manual_booking_is_not_released_online(db: Session, fake) -> None:
    booking = gateway_booking(db)
    booking.payment_mode = "manual"
    db.commit()
    assert pg.release_booking(db, booking.id).status == "not_online"


def test_a_late_payment_after_release_is_kept_and_flagged(db: Session, fake) -> None:
    """The customer released the hold, then paid anyway on the still-open order."""
    booking = gateway_booking(db)
    order = order_for(db, booking)
    pg.release_booking(db, booking.id)

    outcome = pg.confirm_paid(db, order=order, payment=gw_payment())
    db.commit()

    db.refresh(booking)
    assert outcome.status == "needs_refund" and booking.status == "cancelled"
    assert ledger(db, booking.id) == 1
    assert events(db, booking.id, "payment_needs_refund") == 1


def test_one_unreadable_order_does_not_stop_the_expiry_run(db: Session, fake) -> None:
    bad = _overdue(db)
    bad_order = order_for(db, bad)
    good = _overdue(db)
    order_for(db, good)
    fake.rejected_orders.add(bad_order.provider_order_id)

    report = pg.reconcile_before_expiry(db)

    assert bad.id in report.skipped
    assert good.id in report.expired
