"""Admin booking management endpoints (admin + staff).

Thin router: parse Pydantic input, call one booking-service function, return a
schema. Location access is enforced in the service layer, so staff are limited
to their assigned location. The confirmation email on accept is scheduled via
BackgroundTasks (which opens its own session after the response).
"""

from datetime import date, time
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import (
    EXTRA_TIME_ACCESS,
    STAFF_ACCESS,
    CurrentUser,
    assert_location_access,
    check_origin,
    require_role,
)
from app.models.booking import Booking
from app.schemas.booking import (
    AcceptBookingRequest,
    AdminBookingCreate,
    AdminPreviewRequest,
    BookingItemRead,
    BookingListItem,
    BookingListPage,
    BookingRead,
    BookingUpdate,
    CancelBookingRequest,
    PriceBreakdownRead,
)
from app.schemas.catalog import (
    OpenAvailabilityRead,
    SlotAvailabilityRead,
    SpecialDecorRead,
)
from app.schemas.catalog_admin import LocationAdminRead
from app.services import booking as booking_service
from app.services import catalog as catalog_service
from app.services import catalog_admin as catalog_admin_service
from app.services import email as email_service
from app.services import payments as payments_service
from app.services.slots import actor_kind_from_role, now_ist


class AdminOpenAvailabilityRequest(BaseModel):
    plan_id: int
    location_id: int
    booking_date: date
    duration_minutes: int
    # When editing an existing booking, exclude its own window so a shrink/move
    # doesn't block its new selection.
    booking_id: int | None = None


class ExtraTimeAvailabilityRequest(BaseModel):
    plan_id: int
    location_id: int
    booking_date: date
    start_time: time
    duration_minutes: int
    # When editing, exclude the booking's own window.
    booking_id: int | None = None


class ExtraTimeAvailabilityRead(BaseModel):
    """Most extra minutes that fit; null means nothing limits it."""

    max_extra_minutes: int | None


class AdminSlotAvailabilityRequest(BaseModel):
    plan_id: int
    location_id: int
    booking_date: date
    # When editing an existing booking, exclude its own window from availability.
    booking_id: int | None = None


class LateBookingToggleRequest(BaseModel):
    """Staff/admin toggle for a branch's late-online-booking switch."""

    allow: bool

router = APIRouter(
    prefix="/api/v1/admin",
    tags=["admin-bookings"],
    dependencies=[Depends(require_role(*STAFF_ACCESS)), Depends(check_origin)],
)


def to_booking_read(db: Session, booking: Booking) -> BookingRead:
    """Assemble a BookingRead with derived amounts and add-on items."""
    amounts = payments_service.derive_amounts_for_booking(db, booking)
    items = [
        BookingItemRead(
            kind=item.kind,
            item_id=item.item_id,
            name_snapshot=item.name_snapshot,
            price_paise=item.price_paise,
            quantity=item.quantity,
            weight_half_kg=item.weight_half_kg,
        )
        for item in booking_service.list_booking_items(db, booking.id)
    ]
    payments = payments_service.to_payment_reads(
        payments_service.list_payments(db, booking.id)
    )
    return BookingRead(
        id=booking.id,
        booking_reference=booking.booking_reference,
        public_token=booking.public_token,
        location_id=booking.location_id,
        plan_id=booking.plan_id,
        slot_id=booking.slot_id,
        start_time=booking.start_time,
        duration_minutes=booking.duration_minutes,
        extra_minutes=booking.extra_minutes,
        extra_time_price_paise=booking.extra_time_price_paise,
        booking_date=booking.booking_date,
        status=booking.status,
        booking_name=booking.booking_name,
        email=booking.email,
        phone=booking.phone,
        special_person_name=booking.special_person_name,
        name_on_cake=booking.name_on_cake,
        message=booking.message,
        people=booking.people,
        kids=booking.kids,
        occasion_id=booking.occasion_id,
        plan_price_paise=booking.plan_price_paise,
        extra_guest_paise=booking.extra_guest_paise,
        subtotal_paise=booking.subtotal_paise,
        discount_paise=booking.discount_paise,
        food_paise=booking.food_paise,
        other_paise=booking.other_paise,
        cleaning_paise=booking.cleaning_paise,
        led_name=booking.led_name,
        coupon_code=booking.coupon_code,
        coupon_discount_paise=booking.coupon_discount_paise,
        total_paise=booking.total_paise,
        advance_paise=booking.advance_paise,
        amount_paid_paise=amounts.amount_paid_paise,
        amount_due_paise=amounts.amount_due_paise,
        is_paid=amounts.is_paid,
        payment_mode=booking.payment_mode,
        needs_refund=payments_service.needs_refund(
            db, booking, amounts.amount_paid_paise
        ),
        items=items,
        payments=payments,
        created_at=booking.created_at,
    )


def _to_list_item(db: Session, booking: Booking) -> BookingListItem:
    amounts = payments_service.derive_amounts_for_booking(db, booking)
    plan_title, slot_description = catalog_service.booking_plan_and_slot_labels(
        db,
        booking.plan_id,
        booking.slot_id,
        start_time=booking.start_time,
        duration_minutes=booking.duration_minutes,
        extra_minutes=booking.extra_minutes,
    )
    occasion_name = catalog_service.booking_occasion_name(db, booking.occasion_id)
    items = booking_service.list_booking_items(db, booking.id)
    special_decor = [i.name_snapshot for i in items if i.kind == "decor"]
    cake_items = [i for i in items if i.kind == "cake"]
    cakes = [i.name_snapshot for i in cake_items]
    combos = [i.name_snapshot for i in items if i.kind == "combo"]
    # Cake weight comes from the first cake line (a booking carries one cake).
    cake_weight_half_kg = cake_items[0].weight_half_kg if cake_items else None
    map_url = catalog_service.location_map_url(db, booking.location_id)
    return BookingListItem(
        id=booking.id,
        booking_reference=booking.booking_reference,
        booking_date=booking.booking_date,
        status=booking.status,
        booking_name=booking.booking_name,
        phone=booking.phone,
        special_person_name=booking.special_person_name,
        people=booking.people,
        kids=booking.kids,
        plan_title=plan_title,
        slot_description=slot_description,
        occasion_name=occasion_name,
        special_decor=special_decor,
        cakes=cakes,
        combos=combos,
        name_on_cake=booking.name_on_cake,
        cake_weight_half_kg=cake_weight_half_kg,
        led_name=booking.led_name,
        map_url=map_url,
        discount_paise=booking.discount_paise,
        total_paise=booking.total_paise,
        advance_paise=booking.advance_paise,
        amount_paid_paise=amounts.amount_paid_paise,
        amount_due_paise=amounts.amount_due_paise,
        is_paid=amounts.is_paid,
        created_at=booking.created_at,
    )


@router.get("/bookings", response_model=BookingListPage)
def list_bookings(
    location_id: int,
    booking_date: date | None = Query(default=None, alias="date"),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None),
    search_in: Literal[
        "any", "customer_name", "phone", "booking_ref",
        "occasion_person", "name_on_cake",
    ] = Query(default="any"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> BookingListPage:
    items, total = booking_service.list_bookings(
        db,
        actor,
        location_id=location_id,
        on=booking_date,
        date_from=date_from,
        date_to=date_to,
        status=status_filter,
        q=q,
        search_in=search_in,
        limit=limit,
        offset=offset,
    )
    return BookingListPage(
        items=[_to_list_item(db, b) for b in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/bookings/preview", response_model=PriceBreakdownRead)
def preview_booking(
    body: AdminPreviewRequest,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> PriceBreakdownRead:
    return booking_service.preview_booking(db, body, actor=actor, is_customer=False)


@router.get(
    "/booking-options/special-decor", response_model=list[SpecialDecorRead]
)
def list_booking_special_decor(
    location_id: int,
    booking_date: date | None = Query(default=None, alias="date"),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
    db: Session = Depends(get_db),
) -> list[SpecialDecorRead]:
    """Decor choices for the admin booking form, including 'admin_only' items."""
    assert_location_access(actor, location_id)
    return catalog_service.list_special_decor(
        db,
        location_id,
        booking_date or now_ist().date(),
        include_admin_only=True,
    )


@router.post("/bookings/open-availability", response_model=list[OpenAvailabilityRead])
def open_availability(
    body: AdminOpenAvailabilityRequest,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> list[OpenAvailabilityRead]:
    """OPEN-mode candidate start times for the admin booking form.

    Uses the actor's role for time-rule exemptions (admins are exempt from
    future-start/cutoff; staff are not), mirroring the slot availability flow.
    """
    return catalog_service.generate_open_availability(
        db,
        body.plan_id,
        body.location_id,
        body.booking_date,
        body.duration_minutes,
        actor=actor_kind_from_role(actor.role),
        exclude_booking_id=body.booking_id,
    )


@router.post(
    "/bookings/extra-time-availability", response_model=ExtraTimeAvailabilityRead
)
def extra_time_availability(
    body: ExtraTimeAvailabilityRequest,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*EXTRA_TIME_ACCESS)),
) -> ExtraTimeAvailabilityRead:
    """How many extra minutes fit after a window (admin/receptionist, OPEN mode).

    Drives the hint on the booking form; the save path re-checks authoritatively.
    """
    assert_location_access(actor, body.location_id)
    return ExtraTimeAvailabilityRead(
        max_extra_minutes=catalog_service.max_extra_minutes(
            db,
            body.plan_id,
            body.location_id,
            body.booking_date,
            body.start_time,
            body.duration_minutes,
            exclude_booking_id=body.booking_id,
        )
    )


@router.post("/bookings/slot-availability", response_model=list[SlotAvailabilityRead])
def slot_availability(
    body: AdminSlotAvailabilityRequest,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> list[SlotAvailabilityRead]:
    """SLOT-mode availability for the admin booking form.

    Uses the actor's role for time-rule exemptions and can exclude the booking
    being edited so its own slot isn't shown as taken on the same date.
    """
    return catalog_service.list_slots_with_availability(
        db,
        body.plan_id,
        body.location_id,
        body.booking_date,
        actor=actor_kind_from_role(actor.role),
        exclude_booking_id=body.booking_id,
    )


@router.post("/bookings", response_model=BookingRead, status_code=status.HTTP_201_CREATED)
def create_booking(
    body: AdminBookingCreate,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> BookingRead:
    booking = booking_service.create_admin_booking(db, body, actor)
    return to_booking_read(db, booking)


@router.get("/bookings/{booking_id}", response_model=BookingRead)
def get_booking(
    booking_id: int,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> BookingRead:
    booking = booking_service.get_booking(db, booking_id, actor)
    return to_booking_read(db, booking)


@router.patch("/bookings/{booking_id}", response_model=BookingRead)
def update_booking(
    booking_id: int,
    body: BookingUpdate,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> BookingRead:
    booking = booking_service.update_booking(db, booking_id, body, actor)
    return to_booking_read(db, booking)


@router.post("/bookings/{booking_id}/accept", response_model=BookingRead)
def accept_booking(
    booking_id: int,
    background_tasks: BackgroundTasks,
    body: AcceptBookingRequest | None = None,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> BookingRead:
    override = body.override_advance if body is not None else False
    booking = booking_service.accept_booking(
        db, booking_id, override_advance=override, actor=actor
    )
    if booking.confirmation_sent_at is None:
        background_tasks.add_task(email_service.send_confirmation, booking.id)
    return to_booking_read(db, booking)


@router.post("/bookings/{booking_id}/reject", response_model=BookingRead)
def reject_booking(
    booking_id: int,
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> BookingRead:
    booking = booking_service.reject_booking(db, booking_id, actor=actor)
    return to_booking_read(db, booking)


@router.post("/bookings/{booking_id}/review", response_model=BookingRead)
def review_booking(
    booking_id: int,
    db: Session = Depends(get_db),
    # Admin-only: reinstating an expired booking is an admin recovery action.
    actor: CurrentUser = Depends(require_role("admin")),
) -> BookingRead:
    """Reinstate an expired booking to 'pending' (admin only).

    Re-checks slot availability; returns 409 if the window is no longer free.
    Once pending, the booking flows through the normal edit + accept path.
    """
    booking = booking_service.review_booking(db, booking_id, actor=actor)
    return to_booking_read(db, booking)


@router.post("/bookings/{booking_id}/cancel", response_model=BookingRead)
def cancel_booking(
    booking_id: int,
    body: CancelBookingRequest | None = None,
    db: Session = Depends(get_db),
    # Admin-only (NOT staff): cancelling an accepted booking is an admin action.
    actor: CurrentUser = Depends(require_role("admin")),
) -> BookingRead:
    """Cancel a pending/accepted booking (admin only, any time).

    Sets status to 'cancelled' (frees the slot) and appends the optional reason
    to the booking message. Distinct from reject.
    """
    reason = body.reason if body is not None else None
    booking = booking_service.cancel_booking(
        db, booking_id, reason=reason, actor=actor
    )
    return to_booking_read(db, booking)


@router.patch(
    "/locations/{location_id}/late-booking", response_model=LocationAdminRead
)
def set_late_booking(
    location_id: int,
    body: LateBookingToggleRequest,
    db: Session = Depends(get_db),
    # Staff-accessible (admin, staff, receptionist); the service enforces the
    # 21:15 IST gate for non-admins and the per-location access check.
    actor: CurrentUser = Depends(require_role(*STAFF_ACCESS)),
) -> LocationAdminRead:
    """Enable/disable late online booking for a branch (staff after 9:15 PM IST)."""
    location = catalog_admin_service.set_location_late_booking(
        db, location_id, allow=body.allow, actor=actor
    )
    return catalog_admin_service.to_location_admin_read(location)
