"""Online payment rules for gateway bookings.

A *gateway booking* is a customer booking whose advance is paid through a payment
account (Cashfree today). It holds its slot as ``pending`` while the customer
pays, and becomes ``accepted`` automatically when a payment is CONFIRMED. All the
money rules live here; the gateway itself is only reached through
``app.integrations.payments``.

Rules this module keeps (spec cashfree-payments):

* The amount charged is computed on the server (``online_advance_paise``).
* The ONLY place a gateway payment reaches the ledger is ``confirm_paid``: it locks
  the booking row, records the payment once, and accepts the booking in the same
  transaction. A repeated or concurrent delivery changes nothing.
* A success is confirmed with the gateway's own API before it is trusted.
* A booking is never expired while a payment may still land, and never while money
  is recorded on it.
* Money that arrives for a booking that can no longer be accepted is kept in the
  ledger and flagged for a manual refund, never silently lost.

Callers own the transaction for the helper functions; the entry points
(``handle_webhook``, ``start_checkout``, ``reconcile_before_expiry``) commit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import (
    GatewayRejectedError,
    GatewayUnavailableError,
    SlotUnavailableError,
    ValidationFailedError,
    WebhookSignatureError,
)
from app.core.logging import get_logger
from app.core.payment_config import (
    get_payment_config,
    normalize_public_url,
    webhook_url,
)
from app.integrations.payments import (
    GatewayPayment,
    OrderRequest,
    WebhookEvent,
    get_payment_provider,
)
from app.models.booking import Booking
from app.models.location import Location
from app.models.payment import Payment
from app.models.payment_order import PaymentOrder, PaymentWebhookEvent
from app.services import leads as leads_service
from app.services import meta_tracking
from app.services import payments as payments_service
from app.services.booking import _assert_no_overlap
from app.services.events import write_booking_event

log = get_logger("app.services.payment_gateway")

# A retry never leaves the customer less than this much time to pay.
MIN_ORDER_MINUTES = 5
# Cashfree rejects an order that expires in under about 15 minutes (verified in the
# sandbox: 12 minutes rejected, 16 accepted). The order is therefore always open at
# least this long, whatever the slot hold is; the hold (and the customer countdown)
# stay as configured, and the expiry job waits for an open order before releasing.
GATEWAY_MIN_ORDER_EXPIRY_MINUTES = 16
# A retry may extend the hold, but never beyond this multiple of the normal hold.
MAX_HOLD_MULTIPLE = 2


# --- The amount ------------------------------------------------------------------
def online_advance_paise(total_paise: int, resolved_advance_paise: int) -> int:
    """What the customer pays online.

    ``resolved_advance_paise`` is the branch's advance (highest matching rule, else
    the plan's advance). It is raised to the configured minimum and never exceeds
    the booking total. A zero total charges nothing.
    """
    if total_paise <= 0:
        return 0
    amount = max(resolved_advance_paise, settings.ONLINE_ADVANCE_MIN_PAISE)
    return min(amount, total_paise)


# --- Recording a confirmed payment ---------------------------------------------------
ConfirmStatus = Literal[
    "duplicate", "accepted", "reinstated", "recorded", "underpaid", "needs_refund"
]


@dataclass(frozen=True)
class ConfirmOutcome:
    status: ConfirmStatus

    @property
    def accepted_now(self) -> bool:
        """True when this call turned the booking into ``accepted``."""
        return self.status in ("accepted", "reinstated")


def _lock_booking(db: Session, booking_id: int) -> Booking:
    return db.execute(
        select(Booking).where(Booking.id == booking_id).with_for_update()
    ).scalar_one()


def _mark_order(db: Session, order: PaymentOrder, status: str) -> None:
    """Move an order's status forward. ``paid`` is final and never moves back."""
    if order.status == "paid":
        return
    if status == "paid" or order.status == "active":
        order.status = status


def _accept(db: Session, booking: Booking, *, via: str, reinstated: bool) -> None:
    """Accept a booking on behalf of the system (no staff user)."""
    old_status = booking.status
    booking.status = "accepted"
    detail: dict = {"status": "accepted", "via": via}
    if reinstated:
        detail["reinstated"] = True
    write_booking_event(
        db,
        booking.id,
        "accepted",
        actor_user_id=None,
        old_value={"status": old_status},
        new_value=detail,
    )
    leads_service.on_booking_status_changed(db, booking, "accepted")


def _flag_for_refund(db: Session, booking: Booking, payment: GatewayPayment, reason: str) -> None:
    write_booking_event(
        db,
        booking.id,
        "payment_needs_refund",
        new_value={
            "reason": reason,
            "booking_status": booking.status,
            "amount_paise": payment.amount_paise,
            "provider_ref": payment.provider_ref,
        },
    )
    log.warning(
        "payment_needs_refund",
        booking_id=booking.id,
        reason=reason,
        booking_status=booking.status,
    )


def _try_reinstate(db: Session, booking: Booking) -> bool:
    """Put an expired booking back to accepted if its slot is still free."""
    try:
        _assert_no_overlap(
            db,
            location_id=booking.location_id,
            plan_id=booking.plan_id,
            booking_date=booking.booking_date,
            start=booking.start_time,
            duration_minutes=(booking.duration_minutes or 0) + booking.extra_minutes,
            exclude_booking_id=booking.id,
        )
        with db.begin_nested():
            booking.status = "accepted"
            db.flush()  # the database exclusion constraint is the final word
    except (SlotUnavailableError, IntegrityError):
        db.refresh(booking)
        return False
    return True


def confirm_paid(
    db: Session, *, order: PaymentOrder, payment: GatewayPayment, via: str = "gateway"
) -> ConfirmOutcome:
    """Record a CONFIRMED successful payment and accept the booking, once.

    Runs inside the caller's transaction (the caller commits). Safe to call any
    number of times, concurrently, for the same payment.
    """
    booking = _lock_booking(db, order.booking_id)

    already = db.execute(
        select(Payment.id).where(
            Payment.provider == order.provider,
            Payment.provider_account == order.account_key,
            Payment.provider_ref == payment.provider_ref,
        )
    ).first()
    if already is not None:
        _mark_order(db, order, "paid")
        return ConfirmOutcome("duplicate")

    paid_before = payments_service.amount_paid_paise(db, booking.id)
    row = Payment(
        booking_id=booking.id,
        method=payment.method,
        channel="cashfree",
        amount_paise=payment.amount_paise,
        recorded_by_user_id=None,
        provider=order.provider,
        provider_account=order.account_key,
        provider_ref=payment.provider_ref,
        note=f"Online payment {order.provider_order_id}",
    )
    if payment.paid_at is not None:
        row.received_at = payment.paid_at
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        # Another worker recorded this payment first; the unique index caught it.
        _mark_order(db, order, "paid")
        return ConfirmOutcome("duplicate")

    recorded: dict = {
        "method": payment.method,
        "channel": "cashfree",
        "amount_paise": payment.amount_paise,
        "order_id": order.provider_order_id,
        "provider_ref": payment.provider_ref,
    }
    if payment.amount_paise != order.amount_paise:
        recorded["amount_mismatch"] = {
            "expected_paise": order.amount_paise,
            "received_paise": payment.amount_paise,
        }
        log.warning(
            "payment_amount_mismatch",
            booking_id=booking.id,
            expected_paise=order.amount_paise,
            received_paise=payment.amount_paise,
        )
    write_booking_event(db, booking.id, "payment_recorded", new_value=recorded)
    _mark_order(db, order, "paid")

    paid_after = paid_before + payment.amount_paise
    enough = paid_after >= booking.advance_paise

    # Meta ads: the booking's one Purchase, only for money this booking keeps
    # (never for a payment flagged for refund). A no-op if it already has one.
    if booking.status == "pending":
        if enough:
            _accept(db, booking, via=via, reinstated=False)
            meta_tracking.track_purchase(db, booking, row)
            return ConfirmOutcome("accepted")
        meta_tracking.track_purchase(db, booking, row)
        return ConfirmOutcome("underpaid")

    if booking.status == "accepted":
        if booking.advance_paise > 0 and paid_before >= booking.advance_paise:
            # The advance was already covered, so this is a second payment.
            _flag_for_refund(db, booking, payment, "advance already paid")
            return ConfirmOutcome("needs_refund")
        meta_tracking.track_purchase(db, booking, row)
        return ConfirmOutcome("recorded")

    if booking.status == "expired" and enough and _try_reinstate(db, booking):
        old = "expired"
        write_booking_event(
            db,
            booking.id,
            "accepted",
            old_value={"status": old},
            new_value={"status": "accepted", "via": via, "reinstated": True},
        )
        leads_service.on_booking_status_changed(db, booking, "accepted")
        meta_tracking.track_purchase(db, booking, row)
        return ConfirmOutcome("reinstated")

    _flag_for_refund(db, booking, payment, f"booking is {booking.status} and cannot be accepted")
    return ConfirmOutcome("needs_refund")


def _record_failure(db: Session, order: PaymentOrder, event: WebhookEvent) -> str:
    """A failed or abandoned attempt: note it, but never disturb a paid booking."""
    if order.status == "paid":
        return "ignored"
    booking = db.get(Booking, order.booking_id)
    _mark_order(db, order, "failed")
    if booking is not None and booking.status == "pending":
        write_booking_event(
            db,
            booking.id,
            "payment_failed",
            new_value={
                "attempt": order.attempt,
                "result": event.kind,
                "provider_ref": event.payment.provider_ref if event.payment else None,
            },
        )
    return "failure_recorded"


# --- Webhooks ------------------------------------------------------------------------
@dataclass(frozen=True)
class WebhookResult:
    outcome: str
    booking_id: int | None = None
    accepted_now: bool = False


def _claim_event(db: Session, order: PaymentOrder, event_key: str) -> PaymentWebhookEvent | None:
    """Record that this event is being handled. None means it was handled before."""
    record = PaymentWebhookEvent(
        provider=order.provider,
        account_key=order.account_key,
        event_key=event_key,
        provider_order_id=order.provider_order_id,
        outcome="received",
    )
    try:
        with db.begin_nested():
            db.add(record)
            db.flush()
    except IntegrityError:
        return None
    return record


def _confirmed_payment(provider, order: PaymentOrder, claimed: GatewayPayment) -> GatewayPayment:
    """The gateway's own record of this payment, or an error so the webhook is retried."""
    status = provider.get_order(order.provider_order_id)  # may raise Unavailable
    for payment in status.payments:
        if payment.provider_ref == claimed.provider_ref and payment.status == "success":
            return payment
    log.warning("webhook_success_not_confirmed", order_id=order.provider_order_id)
    raise GatewayUnavailableError("The payment is not confirmed by the gateway yet.")


def handle_webhook(
    db: Session, *, account_key: str, raw_body: bytes, headers: dict[str, str]
) -> WebhookResult:
    """Verify, de-duplicate and apply one gateway webhook, then commit.

    Raises WebhookSignatureError / WebhookPayloadError (bad delivery) or
    GatewayUnavailableError (could not confirm; the gateway will retry). In every
    error case nothing is committed.
    """
    account = get_payment_config().get(account_key)
    if account.is_manual:
        raise WebhookSignatureError("This payment account does not accept webhooks.")
    provider = get_payment_provider(account_key)
    event = provider.verify_webhook(raw_body, headers)
    if event.kind == "ignored" or event.provider_order_id is None or event.payment is None:
        return WebhookResult("ignored")

    order = db.execute(
        select(PaymentOrder).where(
            PaymentOrder.provider_order_id == event.provider_order_id,
            PaymentOrder.account_key == account_key,
        )
    ).scalar_one_or_none()
    if order is None:
        log.info("webhook_unknown_order", account=account_key)
        return WebhookResult("unknown_order")

    claim = _claim_event(db, order, event.event_key)
    if claim is None:
        return WebhookResult("duplicate", booking_id=order.booking_id)

    accepted_now = False
    if event.kind == "success":
        confirmed = _confirmed_payment(provider, order, event.payment)
        outcome = confirm_paid(db, order=order, payment=confirmed, via=provider.name)
        accepted_now = outcome.accepted_now
        claim.outcome = outcome.status
    else:
        claim.outcome = _record_failure(db, order, event)
    db.commit()
    return WebhookResult(claim.outcome, booking_id=order.booking_id, accepted_now=accepted_now)


# --- Starting (or resuming) a payment attempt -------------------------------------------
@dataclass(frozen=True)
class CheckoutInfo:
    payment_session_id: str
    mode: str  # sandbox | production (what the browser SDK needs)
    provider_order_id: str
    amount_paise: int
    expires_at: datetime
    attempt: int


def _site_and_api_urls() -> tuple[str, str]:
    return (
        normalize_public_url(settings.PUBLIC_SITE_URL, "PUBLIC_SITE_URL"),
        normalize_public_url(settings.PUBLIC_API_URL, "PUBLIC_API_URL"),
    )


def start_checkout(db: Session, booking_id: int, *, now: datetime | None = None) -> CheckoutInfo:
    """Create (or resume) the payment attempt for a pending gateway booking.

    Resumes the active order when one is still open; otherwise creates a new order
    with a new order id (an order is never reused after it failed). Commits.
    """
    now = now or datetime.now(UTC)
    booking = _lock_booking(db, booking_id)
    if booking.payment_mode != "gateway":
        raise ValidationFailedError("This booking is not paid online.")
    if booking.status != "pending":
        raise ValidationFailedError("This booking can no longer be paid online.")
    if booking.hold_expires_at is None or booking.hold_expires_at <= now:
        raise ValidationFailedError("The time to pay has ended. Please book again.")
    if booking.advance_paise <= 0:
        raise ValidationFailedError("There is nothing to pay online for this booking.")

    orders = list(
        db.execute(
            select(PaymentOrder)
            .where(PaymentOrder.booking_id == booking.id)
            .order_by(PaymentOrder.attempt)
        ).scalars()
    )
    latest = orders[-1] if orders else None
    config = get_payment_config()

    if (
        latest is not None
        and latest.status == "active"
        and latest.payment_session_id
        and latest.expires_at > now + timedelta(minutes=1)
    ):
        provider = get_payment_provider(latest.account_key)
        return CheckoutInfo(
            payment_session_id=latest.payment_session_id,
            mode=getattr(provider, "checkout_mode", ""),
            provider_order_id=latest.provider_order_id,
            amount_paise=latest.amount_paise,
            expires_at=booking.hold_expires_at,
            attempt=latest.attempt,
        )

    location = db.get(Location, booking.location_id)
    if latest is not None:
        account_key = latest.account_key  # a retry stays on the same account
    elif location is not None:
        account_key = config.account_key_for_branch(location.slug)
    else:
        raise ValidationFailedError("The booking's branch is no longer valid.")
    if config.get(account_key).is_manual:
        raise ValidationFailedError("Online payment is not available for this branch.")

    # A retry may need the hold stretched a little (the gateway wants an order to
    # stay open at least MIN_ORDER_MINUTES), but never beyond a fixed ceiling.
    new_expiry = max(booking.hold_expires_at, now + timedelta(minutes=MIN_ORDER_MINUTES))
    ceiling = booking.created_at + timedelta(minutes=settings.GATEWAY_HOLD_MINUTES) * (
        MAX_HOLD_MULTIPLE
    )
    if new_expiry > ceiling:
        raise ValidationFailedError("The time to pay has ended. Please book again.")

    # What Cashfree is told: never shorter than its minimum, so an order can stay
    # open a little past the slot hold. Late payments are handled by reconcile.
    order_expiry = max(new_expiry, now + timedelta(minutes=GATEWAY_MIN_ORDER_EXPIRY_MINUTES))

    attempt = (latest.attempt + 1) if latest is not None else 1
    provider = get_payment_provider(account_key)
    site_url, api_url = _site_and_api_urls()
    request = OrderRequest(
        provider_order_id=f"{booking.booking_reference}-{attempt}",
        booking_reference=booking.booking_reference,
        amount_paise=booking.advance_paise,
        customer_phone=booking.phone or "",
        branch_name=location.name if location else "",
        branch_slug=location.slug if location else "",
        return_url=f"{site_url}/booking-status?token={booking.public_token}",
        notify_url=webhook_url(api_url, provider.name, account_key),
        expires_at=order_expiry,
    )
    created = provider.create_order(request)  # may raise; nothing is changed yet

    booking.hold_expires_at = new_expiry
    db.add(
        PaymentOrder(
            booking_id=booking.id,
            provider=provider.name,
            account_key=account_key,
            provider_order_id=request.provider_order_id,
            cf_order_id=created.cf_order_id,
            payment_session_id=created.payment_session_id,
            amount_paise=request.amount_paise,
            status="active",
            attempt=attempt,
            expires_at=order_expiry,
        )
    )
    db.commit()
    return CheckoutInfo(
        payment_session_id=created.payment_session_id or "",
        mode=getattr(provider, "checkout_mode", ""),
        provider_order_id=request.provider_order_id,
        amount_paise=request.amount_paise,
        expires_at=new_expiry,
        attempt=attempt,
    )


# --- Reconciling with the gateway ---------------------------------------------------------
@dataclass
class ReconcileResult:
    paid: bool = False
    in_flight: bool = False  # an order is open or a payment is pending: do not expire
    accepted_now: bool = False
    # A payment attempt is actually under way at the gateway (not just an open order).
    attempt_pending: bool = False


def reconcile_booking(db: Session, booking_id: int) -> ReconcileResult:
    """Ask the gateway about every attempt of a booking and apply what it says.

    Runs inside the caller's transaction. Raises GatewayUnavailableError when the
    gateway cannot be asked; callers then leave the booking alone.
    """
    result = ReconcileResult()
    orders = list(
        db.execute(
            select(PaymentOrder)
            .where(PaymentOrder.booking_id == booking_id)
            .order_by(PaymentOrder.attempt)
        ).scalars()
    )
    for order in orders:
        provider = get_payment_provider(order.account_key)
        status = provider.get_order(order.provider_order_id)
        for payment in status.payments:
            if payment.status == "success":
                outcome = confirm_paid(db, order=order, payment=payment, via=provider.name)
                result.paid = True
                result.accepted_now = result.accepted_now or outcome.accepted_now
            elif payment.status == "pending":
                result.in_flight = True
                result.attempt_pending = True
        if status.state == "active":
            result.in_flight = True
        elif status.state in ("expired", "terminated") and order.status == "active":
            order.status = "expired"
    return result


@dataclass
class ExpiryReport:
    expired: list[int] = field(default_factory=list)
    accepted: list[int] = field(default_factory=list)
    skipped: list[int] = field(default_factory=list)


def reconcile_before_expiry(db: Session, *, now: datetime | None = None) -> ExpiryReport:
    """Release or accept gateway bookings whose hold and grace have both ended.

    For each one the gateway is asked first: a paid booking is accepted, a payment
    still in flight is left alone, and only an order with no payment is expired. A
    booking with money already on it, or one the gateway cannot be asked about, is
    skipped and looked at again on the next run. Idempotent. Commits per booking.
    """
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(minutes=settings.GATEWAY_GRACE_MINUTES)
    report = ExpiryReport()
    candidate_ids = list(
        db.execute(
            select(Booking.id).where(
                Booking.status == "pending",
                Booking.payment_mode == "gateway",
                Booking.hold_expires_at.is_not(None),
                Booking.hold_expires_at < cutoff,
            )
        ).scalars()
    )
    for booking_id in candidate_ids:
        try:
            booking = _lock_booking(db, booking_id)
            if booking.status != "pending":
                db.rollback()
                continue
            if payments_service.amount_paid_paise(db, booking.id) > 0:
                # Money is on this booking: staff must settle it, never auto-release.
                log.warning("expiry_skipped_money_recorded", booking_id=booking.id)
                db.rollback()
                report.skipped.append(booking_id)
                continue
            result = reconcile_booking(db, booking.id)
            if result.paid:
                db.commit()
                report.accepted.append(booking_id)
            elif result.in_flight:
                db.commit()
                report.skipped.append(booking_id)
            else:
                booking.status = "expired"
                write_booking_event(
                    db,
                    booking.id,
                    "expired",
                    old_value={"status": "pending"},
                    new_value={"status": "expired", "reason": "online payment not completed"},
                )
                leads_service.on_booking_status_changed(db, booking, "expired")
                db.commit()
                report.expired.append(booking_id)
        except (GatewayUnavailableError, GatewayRejectedError):
            # Cannot be checked (outage, or the gateway refused the lookup): leave this
            # booking for the next run and carry on with the others.
            db.rollback()
            log.warning("expiry_gateway_check_failed", booking_id=booking_id)
            report.skipped.append(booking_id)
    return report


# --- What the customer page shows ---------------------------------------------------------
@dataclass(frozen=True)
class PaymentView:
    payment_mode: str
    payment_state: str  # none | awaiting | failed | paid
    hold_expires_at: datetime | None
    can_retry: bool


def public_payment_view(
    db: Session, booking: Booking, *, now: datetime | None = None
) -> PaymentView:
    """The online-payment facts the customer status page needs."""
    if booking.payment_mode != "gateway":
        return PaymentView("manual", "none", None, False)
    now = now or datetime.now(UTC)
    latest = db.execute(
        select(PaymentOrder)
        .where(PaymentOrder.booking_id == booking.id)
        .order_by(PaymentOrder.attempt.desc())
        .limit(1)
    ).scalar_one_or_none()
    paid = payments_service.amount_paid_paise(db, booking.id) >= booking.advance_paise > 0
    if paid or booking.status == "accepted":
        state = "paid"
    elif latest is not None and latest.status == "failed":
        state = "failed"
    else:
        state = "awaiting"
    holding = (
        booking.status == "pending"
        and booking.hold_expires_at is not None
        and booking.hold_expires_at > now
    )
    can_retry = holding and state != "paid"  # /pay resumes an open order or starts a new one
    return PaymentView("gateway", state, booking.hold_expires_at, can_retry)


def refresh_booking(db: Session, booking_id: int) -> ReconcileResult:
    """Ask the gateway about a pending online booking, apply the answer, commit.

    Used when the customer returns from the checkout. A gateway outage is not an
    error here: the page simply shows the last known state.
    """
    booking = _lock_booking(db, booking_id)
    if booking.payment_mode != "gateway" or booking.status != "pending":
        db.rollback()
        return ReconcileResult()
    try:
        result = reconcile_booking(db, booking.id)
    except (GatewayUnavailableError, GatewayRejectedError):
        db.rollback()
        return ReconcileResult()
    db.commit()
    return result


# --- Giving up a held booking ---------------------------------------------------------------
ReleaseStatus = Literal[
    "released",  # the slot is free again
    "already_released",  # it was already expired, rejected or cancelled
    "paid",  # it is paid and confirmed; it cannot be given up here
    "in_progress",  # a payment is being processed right now
    "money_recorded",  # money is on it (for example a part payment); staff must settle it
    "unavailable",  # the gateway could not be asked, so nothing was changed
    "not_online",  # a manual booking; staff handle it
]


@dataclass(frozen=True)
class ReleaseOutcome:
    status: ReleaseStatus
    accepted_now: bool = False
    booking_id: int | None = None


def release_booking(
    db: Session, booking_id: int, *, reason: str = "released by the customer"
) -> ReleaseOutcome:
    """Give up a held online booking so its slot is free at once. Commits.

    Only done when it is safe: the booking is still pending, has no money recorded,
    and the gateway (asked directly) shows no payment and none under way. A booking
    that turns out to be paid is accepted instead, never cancelled. If the gateway
    cannot be asked, nothing changes: an unknown state is never treated as unpaid.
    """
    booking = _lock_booking(db, booking_id)

    def done(status: ReleaseStatus, *, accepted_now: bool = False) -> ReleaseOutcome:
        return ReleaseOutcome(status, accepted_now=accepted_now, booking_id=booking_id)

    if booking.payment_mode != "gateway":
        db.rollback()
        return done("not_online")
    if booking.status == "accepted":
        db.rollback()
        return done("paid")
    if booking.status != "pending":
        db.rollback()
        return done("already_released")
    if payments_service.amount_paid_paise(db, booking.id) > 0:
        db.rollback()
        return done("money_recorded")

    try:
        result = reconcile_booking(db, booking.id)
    except (GatewayUnavailableError, GatewayRejectedError):
        db.rollback()
        return done("unavailable")
    if result.paid:
        # The gateway has the money: this booking is confirmed, not released.
        status: ReleaseStatus = "paid" if booking.status == "accepted" else "money_recorded"
        db.commit()
        return done(status, accepted_now=result.accepted_now)
    if result.attempt_pending:
        db.commit()
        return done("in_progress")

    booking.status = "cancelled"
    for order in db.execute(
        select(PaymentOrder).where(
            PaymentOrder.booking_id == booking.id, PaymentOrder.status == "active"
        )
    ).scalars():
        order.status = "expired"
    write_booking_event(
        db,
        booking.id,
        "cancelled",
        old_value={"status": "pending"},
        new_value={"status": "cancelled", "reason": reason},
    )
    leads_service.on_booking_status_changed(db, booking, "cancelled")
    db.commit()
    return done("released")


def release_for_replacement(db: Session, public_token: str) -> None:
    """Free the hold a customer is walking away from by starting a new booking.

    The token proves they own the old booking (it is a secret only their browser
    knows). This is a courtesy and must never get in the way of the new booking: a
    bad token, a booking that cannot be released, or a gateway outage simply leaves
    the old hold to time out as usual.
    """
    booking_id = db.execute(
        select(Booking.id).where(Booking.public_token == public_token)
    ).scalar_one_or_none()
    if booking_id is None:
        return
    try:
        outcome = release_booking(
            db, booking_id, reason="customer started a new booking"
        )
    except Exception:  # noqa: BLE001 - never block the new booking
        db.rollback()
        log.warning("release_for_replacement_failed", booking_id=booking_id)
        return
    if outcome.accepted_now:
        # The old booking was paid after all: send its confirmation as usual.
        from app.services import email as email_service

        try:
            email_service.send_confirmation(booking_id)
        except Exception:  # noqa: BLE001 - email must never fail a booking
            log.warning("confirmation_email_failed", booking_id=booking_id)
