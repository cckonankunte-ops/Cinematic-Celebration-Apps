"""Public booking endpoints: create a booking request and look up status.

Thin router: parse Pydantic input, call one booking-service function, return a
schema. All money and validation live in the service layer. Booking creation is
rate-limited to deter abuse; the status lookup is read-only with no external
calls.
"""

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Request, status
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.errors import GatewayUnavailableError
from app.core.ratelimit import limiter
from app.routers.public.meta_tracking import client_context
from app.schemas.booking import (
    BookingCancelResult,
    BookingCreate,
    CustomerBookingResult,
    PaymentCheckout,
    PriceBreakdownRead,
    PublicBookingStatus,
    PublicPreviewRequest,
)
from app.services import booking as booking_service
from app.services import catalog as catalog_service
from app.services import email as email_service
from app.services import payment_gateway as gateway_service
from app.services.payments import derive_amounts_for_booking

router = APIRouter(prefix="/api/v1/public", tags=["public-bookings"])


@router.post(
    "/bookings",
    response_model=CustomerBookingResult,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("5/minute")
def create_booking(
    request: Request,
    body: BookingCreate = Body(...),
    db: Session = Depends(get_db),
) -> CustomerBookingResult:
    """Create a pending customer booking request (holds the slot)."""
    return booking_service.create_customer_booking(
        db, body, request=client_context(request)
    )


@router.post("/bookings/preview", response_model=PriceBreakdownRead)
@limiter.limit("30/minute")
def preview_booking(
    request: Request,
    body: PublicPreviewRequest = Body(...),
    db: Session = Depends(get_db),
) -> PriceBreakdownRead:
    """Compute a server-authoritative price breakdown (no persistence)."""
    return booking_service.preview_booking(db, body, is_customer=True)


@router.post("/bookings/{public_token}/pay", response_model=PaymentCheckout)
@limiter.limit("10/minute")
def pay_booking(
    request: Request,
    public_token: str,
    db: Session = Depends(get_db),
) -> PaymentCheckout:
    """Open (or resume) the online payment for a pending booking."""
    booking = booking_service.get_booking_by_token(db, public_token)
    info = gateway_service.start_checkout(db, booking.id)
    return PaymentCheckout(
        payment_session_id=info.payment_session_id,
        gateway_mode=info.mode,
        amount_paise=info.amount_paise,
        expires_at=info.expires_at,
    )


@router.post("/bookings/{public_token}/cancel", response_model=BookingCancelResult)
@limiter.limit("10/minute")
def cancel_booking(
    request: Request,
    public_token: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> BookingCancelResult:
    """Give up a held online booking so its slot is free again.

    Only done when it is safe: unpaid, no payment under way, and the payment gateway
    could be asked. Otherwise nothing changes and the outcome says why.
    """
    booking = booking_service.get_booking_by_token(db, public_token)
    outcome = gateway_service.release_booking(db, booking.id)
    if outcome.status == "unavailable":
        raise GatewayUnavailableError(
            "We could not check your payment just now. Please try again in a minute."
        )
    if outcome.accepted_now:
        background_tasks.add_task(email_service.send_confirmation, booking.id)
    return BookingCancelResult(outcome=outcome.status)


@router.get("/bookings/{public_token}", response_model=PublicBookingStatus)
@limiter.limit("30/minute")
def get_booking_status(
    request: Request,
    public_token: str,
    background_tasks: BackgroundTasks,
    refresh: bool = False,
    db: Session = Depends(get_db),
) -> PublicBookingStatus:
    """Booking status by public token.

    With ``refresh=true`` on a pending online booking, the payment gateway is asked
    first (used when the customer returns from checkout). Without it, no external
    calls are made.
    """
    booking = booking_service.get_booking_by_token(db, public_token)
    refreshed = None
    if refresh and booking.payment_mode == "gateway" and booking.status == "pending":
        refreshed = gateway_service.refresh_booking(db, booking.id)
        if refreshed.accepted_now:
            background_tasks.add_task(email_service.send_confirmation, booking.id)
        db.refresh(booking)
    view = gateway_service.public_payment_view(db, booking)
    payment_in_progress = refreshed is not None and refreshed.attempt_pending
    amounts = derive_amounts_for_booking(db, booking)
    plan_title, slot_description = catalog_service.booking_plan_and_slot_labels(
        db,
        booking.plan_id,
        booking.slot_id,
        start_time=booking.start_time,
        duration_minutes=booking.duration_minutes,
        extra_minutes=booking.extra_minutes,
    )
    return PublicBookingStatus(
        booking_reference=booking.booking_reference,
        status=booking.status,
        booking_name=booking.booking_name,
        plan_title=plan_title,
        slot_description=slot_description,
        booking_date=booking.booking_date,
        people=booking.people,
        kids=booking.kids,
        total_paise=amounts.total_paise,
        amount_paid_paise=amounts.amount_paid_paise,
        amount_due_paise=amounts.amount_due_paise,
        is_paid=amounts.is_paid,
        payment_mode=view.payment_mode,
        payment_state=view.payment_state,
        advance_paise=booking.advance_paise,
        hold_expires_at=view.hold_expires_at,
        can_retry=view.can_retry,
        payment_in_progress=payment_in_progress,
    )
