"""Payment ledger service.

Payments are an append-only ledger. Amount due and paid status are DERIVED from
the ledger (never stored):
  amount_paid_paise = sum(payments.amount_paise)
  amount_due_paise  = total_paise - amount_paid_paise   (may be negative = overpaid)
  is_paid           = amount_paid_paise >= total_paise
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import (
    ForbiddenError,
    NotFoundError,
    PaymentAlreadyVoidedError,
    PaymentNotVoidableError,
    ValidationFailedError,
)
from app.core.security import CurrentUser, assert_location_access
from app.models.booking import Booking
from app.models.booking_event import BookingEvent
from app.models.payment import Payment
from app.schemas.payment import DerivedAmounts, PaymentCreate, PaymentRead
from app.services import meta_tracking
from app.services.events import write_booking_event


def amount_paid_paise(db: Session, booking_id: int) -> int:
    """Sum of all recorded payments for a booking (0 if none)."""
    total = db.execute(
        select(func.coalesce(func.sum(Payment.amount_paise), 0)).where(
            Payment.booking_id == booking_id
        )
    ).scalar_one()
    return int(total)


def needs_refund(db: Session, booking: Booking, paid_paise: int) -> bool:
    """True while online money sits on a booking that should not keep it.

    The gateway service flags such a payment with a 'payment_needs_refund' event
    (late payment on an expired/rejected booking, or a second payment). The flag
    clears by itself once staff refund it and void the ledger entry: a booking
    that is not accepted holds no money, an accepted one holds no more than its
    advance.
    """
    if paid_paise <= 0:
        return False
    flagged = db.execute(
        select(BookingEvent.id)
        .where(
            BookingEvent.booking_id == booking.id,
            BookingEvent.event_type == "payment_needs_refund",
        )
        .limit(1)
    ).first()
    if flagged is None:
        return False
    if booking.status != "accepted":
        return True
    return paid_paise > booking.advance_paise


def derive_amounts(total_paise: int, paid_paise: int) -> DerivedAmounts:
    """Compute derived amounts from a booking total and its paid sum."""
    return DerivedAmounts(
        total_paise=total_paise,
        amount_paid_paise=paid_paise,
        amount_due_paise=total_paise - paid_paise,  # negative = overpaid
        is_paid=paid_paise >= total_paise,
    )


def derive_amounts_for_booking(db: Session, booking: Booking) -> DerivedAmounts:
    """Derived amounts for a booking using the current ledger."""
    return derive_amounts(booking.total_paise, amount_paid_paise(db, booking.id))


def record_payment(
    db: Session, booking_id: int, data: PaymentCreate, actor: CurrentUser
) -> Payment:
    """Append a payment and write a payment_recorded audit event, atomically."""
    booking = db.get(Booking, booking_id)
    if booking is None:
        raise NotFoundError("Booking not found.")
    assert_location_access(actor, booking.location_id)

    payment = Payment(
        booking_id=booking_id,
        method=data.method,
        channel=data.channel,
        amount_paise=data.amount_paise,
        recorded_by_user_id=actor.id,
        provider=None,  # manual in Phase 1
        provider_ref=None,
        note=data.note,
    )
    if data.received_at is not None:
        payment.received_at = data.received_at
    db.add(payment)
    db.flush()  # assign received_at default + id

    write_booking_event(
        db,
        booking_id,
        "payment_recorded",
        actor_user_id=actor.id,
        new_value={
            "method": data.method,
            "channel": data.channel,
            "amount_paise": data.amount_paise,
        },
    )
    # Meta ads: the first payment staff record on a website booking (for example a
    # manual UPI advance) is its one Purchase; later payments are a no-op.
    meta_tracking.track_purchase(db, booking, payment)
    db.commit()
    db.refresh(payment)
    return payment


def list_payments(db: Session, booking_id: int) -> list[Payment]:
    """All ledger rows for a booking, oldest first."""
    return list(
        db.execute(
            select(Payment)
            .where(Payment.booking_id == booking_id)
            .order_by(Payment.received_at, Payment.id)
        ).scalars()
    )


def to_payment_reads(payments: list[Payment]) -> list[PaymentRead]:
    """Build PaymentRead list with derived is_voided / voided_by_payment_id.

    A normal payment is 'voided' when some other row's reverses_payment_id ==
    its id. A Reversing_Entry itself is never marked voided.
    """
    reversed_by: dict[int, int] = {}
    for p in payments:
        if p.reverses_payment_id is not None:
            reversed_by[p.reverses_payment_id] = p.id
    out: list[PaymentRead] = []
    for p in payments:
        out.append(
            PaymentRead(
                id=p.id,
                booking_id=p.booking_id,
                method=p.method,
                channel=p.channel,
                amount_paise=p.amount_paise,
                received_at=p.received_at,
                recorded_by_user_id=p.recorded_by_user_id,
                provider=p.provider,
                provider_account=p.provider_account,
                provider_ref=p.provider_ref,
                note=p.note,
                reverses_payment_id=p.reverses_payment_id,
                is_voided=p.id in reversed_by,
                voided_by_payment_id=reversed_by.get(p.id),
            )
        )
    return out


def void_payment(
    db: Session,
    booking_id: int,
    payment_id: int,
    *,
    reason: str,
    actor: CurrentUser,
) -> list[Payment]:
    """Void a payment by inserting a reversing ledger entry. ADMIN-ONLY.

    Appends a negative-amount Reversing_Entry referencing the original and writes
    a payment_voided audit event in ONE transaction; the original row is never
    mutated or deleted. Returns the booking's full ledger oldest-first.

    Raises:
      ForbiddenError (403)              — actor is not an admin.
      NotFoundError (404)               — booking or payment missing / not in booking.
      PaymentNotVoidableError (422)     — target is itself a Reversing_Entry.
      PaymentAlreadyVoidedError (422)   — target already has a reversing entry.
      ValidationFailedError (422)       — blank/missing reason.
    """
    # 1. Admin-only, before any lookup.
    if actor.role != "admin":
        raise ForbiddenError()

    # 2. Load + ownership.
    payment = db.get(Payment, payment_id)
    if payment is None or payment.booking_id != booking_id:
        raise NotFoundError("Payment not found.")
    booking = db.get(Booking, booking_id)
    if booking is None:
        raise NotFoundError("Booking not found.")
    assert_location_access(actor, booking.location_id)

    # 3. Not a reversal.
    if payment.reverses_payment_id is not None:
        raise PaymentNotVoidableError()

    # 4. Not already voided.
    exists = db.execute(
        select(Payment.id).where(Payment.reverses_payment_id == payment_id)
    ).first()
    if exists is not None:
        raise PaymentAlreadyVoidedError()

    # 5. Reason required.
    if reason is None or not reason.strip():
        raise ValidationFailedError("A reason is required to void a payment.")

    # 6. Insert the Reversing_Entry.
    reversal = Payment(
        booking_id=booking_id,
        method=payment.method,  # mirror original method (self-describing)
        channel=payment.channel,  # same channel, so a void nets to zero within it
        amount_paise=-payment.amount_paise,  # negative; allowed by relaxed <> 0 check
        recorded_by_user_id=actor.id,
        provider=None,
        provider_ref=None,
        note=reason,
        reverses_payment_id=payment.id,
    )
    db.add(reversal)
    db.flush()  # assign reversal.id

    # 7. Audit.
    write_booking_event(
        db,
        booking_id,
        "payment_voided",
        actor_user_id=actor.id,
        old_value={
            "payment_id": payment.id,
            "amount_paise": payment.amount_paise,
            "method": payment.method,
        },
        new_value={
            "reversing_payment_id": reversal.id,
            "reason": reason,
            "actor_user_id": actor.id,
        },
    )

    # 8. Commit and return the full ledger.
    db.commit()
    return list_payments(db, booking_id)
