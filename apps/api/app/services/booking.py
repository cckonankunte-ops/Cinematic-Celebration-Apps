"""Booking validation and creation service.

Owns booking transactions. Validation loads and verifies every catalog ID
against the location and booking date; pricing is delegated to the pure
``services.pricing`` module. Double-booking is prevented by the DB partial
unique index ``uq_bookings_active_slot``; on that violation we raise
``SlotUnavailableError``. On a ``booking_reference`` collision we regenerate the
reference and retry.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Interval, and_, delete, false, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import (
    AcceptRequiresAdvanceError,
    BookingDateInPastError,
    ForbiddenError,
    GatewayRejectedError,
    GatewayUnavailableError,
    ItemInvalidError,
    NotFoundError,
    SlotUnavailableError,
    ValidationFailedError,
)
from app.core.payment_config import MANUAL_ACCOUNT, get_payment_config
from app.core.phone import normalize_indian_mobile
from app.core.security import (
    EXTRA_TIME_ACCESS,
    CurrentUser,
    assert_location_access,
)
from app.integrations.payments import OrderRequest, get_payment_provider
from app.models.advance_rule import AdvanceRule
from app.models.booking import Booking
from app.models.booking_item import BookingItem
from app.models.cake import Cake
from app.models.combo_item import ComboItem
from app.models.coupon import Coupon
from app.models.coupon_redemption import CouponRedemption
from app.models.location import Location
from app.models.location_disallowed_time import LocationDisallowedTime
from app.models.payment import Payment
from app.models.plan import Plan
from app.models.plan_pricing import PlanPricing
from app.models.slot import Slot
from app.models.special_decor_item import SpecialDecorItem
from app.schemas.booking import (
    AddonLineRead,
    AdminBookingCreate,
    AdminPreviewRequest,
    BookingCreate,
    BookingUpdate,
    ComboSelectionIn,
    CustomerBookingResult,
    DecorSelectionIn,
    PriceBreakdownRead,
    PublicPreviewRequest,
)
from app.services import coupon as coupon_service
from app.services import leads as leads_service
from app.services import meta_tracking
from app.services import payments as payments_service
from app.services.events import write_booking_event
from app.services.meta_tracking import RequestContext
from app.services.plan_pricing import resolve_duration_pricing
from app.services.pricing import (
    AddonLine,
    ComboSelection,
    DecorSelection,
    PriceBreakdown,
    ValidatedCoupon,
    ValidatedRequest,
    compute_booking_price,
)
from app.services.slots import (
    STAFF_EDIT_GRACE_MINUTES,
    ActorKind,
    DisallowedRange,
    LocationHours,
    is_time_disallowed,
    is_valid_start_minute,
    occupied_window,
    validate_booking_time,
)

_IST = ZoneInfo("Asia/Kolkata")
_MAX_REFERENCE_ATTEMPTS = 5


def can_view_past_bookings(role: str, allowed: bool) -> bool:
    """Admins always may; everyone else only when an admin allowed it for them."""
    return role == "admin" or allowed


# Without past-booking access, a booking stays in the list for this many hours after
# it closes. Keeps an overnight booking (for example 11 PM to 1 AM, dated the day it
# starts) in front of staff after midnight. Mirrored in the admin app
# (``PAST_GRACE_HOURS`` in features/bookings/past-dates.ts).
PAST_BOOKING_GRACE_HOURS = 4


def _now_ist() -> datetime:
    """The current time in Asia/Kolkata (timezone-aware)."""
    return datetime.now(_IST)


def _today_ist() -> date:
    """Return today's date in Asia/Kolkata (booking dates are IST)."""
    return datetime.now(_IST).date()


def _dedupe(ids: list[int]) -> list[int]:
    """Remove duplicate IDs while preserving first-seen order."""
    seen: set[int] = set()
    out: list[int] = []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def _load_valid_plan(db: Session, location_id: int, plan_id: int, on: date) -> Plan:
    plan = db.get(Plan, plan_id)
    if (
        plan is None
        or plan.location_id != location_id
        or not plan.is_active
        or not (plan.effective_from <= on <= plan.effective_to)
    ):
        raise ItemInvalidError("The selected plan is not valid for this location or date.")
    return plan


def _load_valid_slot(db: Session, plan_id: int, slot_id: int, on: date) -> Slot:
    slot = db.get(Slot, slot_id)
    if (
        slot is None
        or slot.plan_id != plan_id
        or not slot.is_active
        or not (slot.effective_from <= on <= slot.effective_to)
    ):
        raise ItemInvalidError("The selected slot is not valid for this plan or date.")
    return slot


@dataclass(frozen=True)
class WindowResolution:
    """The resolved booking window + the slot_id to persist.

    ``slot_id`` is the chosen slot in slot mode, or None in open mode. The
    ``(start_time, duration_minutes)`` pair is the authoritative window for both
    the time-rule pipeline and overlap/pricing, regardless of mode.
    """

    slot_id: int | None
    start_time: time
    duration_minutes: int


def _active_pricing_duration_exists(
    db: Session, plan_id: int, duration_minutes: int, on: date
) -> bool:
    """True when an active plan_pricing row exists for (plan, duration) on a date."""
    return (
        db.execute(
            select(PlanPricing).where(
                PlanPricing.plan_id == plan_id,
                PlanPricing.duration_minutes == duration_minutes,
                PlanPricing.is_active.is_(True),
                PlanPricing.effective_from <= on,
                PlanPricing.effective_to >= on,
            )
        ).scalar_one_or_none()
        is not None
    )


def resolve_booking_window(
    db: Session,
    location: Location,
    plan_id: int,
    *,
    slot_id: int | None,
    start_time: time | None,
    duration_minutes: int | None,
    booking_date: date,
) -> WindowResolution:
    """Resolve the booking window per the location's booking_mode.

    Slot mode: a valid ``slot_id`` is required; the window is the slot's
    ``(start_time, duration_minutes)`` and that slot_id is persisted. Supplying
    an open-mode window instead is a mode mismatch (422).

    Open mode: ``start_time`` (:00/:30) + ``duration_minutes`` (>0) are required
    and taken directly; persisted slot_id is None. Supplying a slot_id is a mode
    mismatch (422). The duration must have an active ``plan_pricing`` row so the
    booking has an authoritative base price (R3.3).
    """
    if location.booking_mode == "open":
        if slot_id is not None:
            raise ValidationFailedError(
                "This branch uses open booking: provide start_time + "
                "duration_minutes, not a slot."
            )
        if start_time is None or duration_minutes is None:
            raise ValidationFailedError(
                "Open booking requires a start_time and duration_minutes."
            )
        if not is_valid_start_minute(start_time):
            raise ValidationFailedError(
                "start_time must be on the hour or half-hour."
            )
        if not _active_pricing_duration_exists(
            db, plan_id, duration_minutes, booking_date
        ):
            raise ItemInvalidError(
                "The selected duration is not offered for this plan."
            )
        return WindowResolution(
            slot_id=None, start_time=start_time, duration_minutes=duration_minutes
        )

    # slot mode (default)
    if start_time is not None or duration_minutes is not None:
        raise ValidationFailedError(
            "This branch uses slot booking: choose a slot, not a start time + "
            "duration."
        )
    if slot_id is None:
        raise ValidationFailedError("A slot must be selected for this branch.")
    slot = _load_valid_slot(db, plan_id, slot_id, booking_date)
    if slot.start_time is None or slot.duration_minutes is None:
        # Legacy/unbackfilled slot without a time window — cannot resolve.
        raise ItemInvalidError("The selected slot has no time window configured.")
    return WindowResolution(
        slot_id=slot.id,
        start_time=slot.start_time,
        duration_minutes=slot.duration_minutes,
    )


def _load_valid_cake(db: Session, location_id: int, cake_id: int, on: date) -> Cake:
    cake = db.get(Cake, cake_id)
    if (
        cake is None
        or cake.location_id != location_id
        or not cake.is_active
        or not (cake.effective_from <= on <= cake.effective_to)
    ):
        raise ItemInvalidError("The selected cake is not valid for this location or date.")
    return cake


def _load_valid_decor(
    db: Session,
    location_id: int,
    decor_id: int,
    on: date,
    *,
    allow_admin_only: bool = False,
) -> SpecialDecorItem:
    decor = db.get(SpecialDecorItem, decor_id)
    if (
        decor is None
        or decor.location_id != location_id
        or not decor.is_active
        or not (decor.effective_from <= on <= decor.effective_to)
        or (decor.category == "admin_only" and not allow_admin_only)
    ):
        raise ItemInvalidError("A selected decor item is not valid for this location or date.")
    return decor


def _load_valid_combo(db: Session, location_id: int, combo_id: int, on: date) -> ComboItem:
    combo = db.get(ComboItem, combo_id)
    if (
        combo is None
        or combo.location_id != location_id
        or not combo.is_active
        or not (combo.effective_from <= on <= combo.effective_to)
    ):
        raise ItemInvalidError("A selected combo is not valid for this location or date.")
    return combo


def validate_booking_request(
    db: Session,
    *,
    location_id: int,
    plan_id: int,
    booking_date: date,
    people: int,
    cake_id: int | None,
    special_decor: list[DecorSelectionIn],
    combos: list[ComboSelectionIn],
    kids: int = 0,
    cake_weight_half_kg: int = 1,
    led_name: str | None = None,
    allow_exceed_max: bool = False,
    allow_past_date: bool = False,
    allow_admin_only: bool = False,
) -> ValidatedRequest:
    """Validate a booking request and return loaded, de-duplicated catalog rows.

    Raises ItemInvalidError (422 ITEM_INVALID) for unknown/invalid items (and
    for selecting more than one cake-baseline or LED-baseline combo),
    BookingDateInPastError (422) for past dates, and ValidationFailedError
    (422 VALIDATION_ERROR) when the guest count or cake weight is out of range.

    ``people`` is the ADULT count and ``kids`` the kid count; a booking needs at
    least one adult (``people >= 1``) and ``kids >= 0``. The plan's
    ``max_people_allowed`` cap applies to the TOTAL guests (``people + kids``).
    ``allow_exceed_max`` lets admin/staff bookings exceed that cap (walk-in
    groups at the venue); customer (public) bookings pass False so the cap is
    enforced for self-service. The adults>=1 floor is always enforced.

    ``allow_past_date`` lets an admin re-price/edit a booking whose date is in
    the past (correcting a completed booking); customers and staff pass False so
    the past-date guard stays. Mirrors the ``allow_exceed_max`` convention.

    Nothing is persisted here; all checks raise before building the
    ValidatedRequest, so a failed validation leaves the session untouched.
    """
    if not allow_past_date and booking_date < _today_ist():
        raise BookingDateInPastError()

    plan = _load_valid_plan(db, location_id, plan_id, booking_date)
    # Window (slot vs open) is resolved/validated separately by
    # resolve_booking_window; item validation here no longer requires a slot.

    if people < 1:
        raise ValidationFailedError("At least one adult is required.")
    if kids < 0:
        raise ValidationFailedError("Kids count cannot be negative.")
    total_guests = people + kids
    if not allow_exceed_max and total_guests > plan.max_people_allowed:
        raise ValidationFailedError(
            "The number of people exceeds the maximum allowed for this plan."
        )

    # Defensive check (the schema also enforces ge=1): cake weight is a positive
    # multiple of 0.5 kg expressed in half-kg integer units.
    if cake_weight_half_kg < 1:
        raise ValidationFailedError("Cake weight must be a positive multiple of 0.5kg.")

    cake = _load_valid_cake(db, location_id, cake_id, booking_date) if cake_id else None

    # Decor: dedupe by id (first-seen order) and SUM quantities for repeated ids.
    decor_quantities: dict[int, int] = {}
    decor_order: list[int] = []
    for sel in special_decor:
        if sel.id not in decor_quantities:
            decor_quantities[sel.id] = 0
            decor_order.append(sel.id)
        decor_quantities[sel.id] += sel.quantity
    decor_selections = [
        DecorSelection(
            item=_load_valid_decor(
                db,
                location_id,
                decor_id,
                booking_date,
                allow_admin_only=allow_admin_only,
            ),
            quantity=decor_quantities[decor_id],
        )
        for decor_id in decor_order
    ]

    # Combos: dedupe ids (combo quantity is always 1).
    combo_ids = _dedupe([sel.id for sel in combos])
    combo_items = [_load_valid_combo(db, location_id, c, booking_date) for c in combo_ids]

    # Multiple-baseline rule (R7.5): at most one combo may absorb the cake, and
    # at most one may absorb LED — otherwise the delta pricing is ambiguous.
    if sum(1 for c in combo_items if c.cake_baseline_paise is not None) > 1:
        raise ItemInvalidError("Only one combo may include a cake.")
    if sum(1 for c in combo_items if c.led_baseline_paise is not None) > 1:
        raise ItemInvalidError("Only one combo may include LED.")

    return ValidatedRequest(
        plan=plan,
        people=people,
        kids=kids,
        cake=cake,
        cake_weight_half_kg=cake_weight_half_kg,
        special_decor=decor_selections,
        combos=[ComboSelection(item=c) for c in combo_items],
        led_name=led_name,
    )


def generate_reference(location: Location, booking_date: date) -> str:
    """Build a human-friendly booking reference: CC-{ABBREV}-{YYYYMMDD}-{HEX}."""
    source = location.slug or location.name
    abbrev = "".join(ch for ch in source if ch.isalnum())[:3].upper() or "LOC"
    hex_part = secrets.token_hex(2).upper()
    return f"CC-{abbrev}-{booking_date.strftime('%Y%m%d')}-{hex_part}"


def _active_advance_rules(db: Session, location_id: int) -> list[AdvanceRule]:
    """Load a branch's active advance rules (passed into pricing to resolve the
    advance payable; AdvanceRule satisfies the pure AdvanceRuleLike shape)."""
    return list(
        db.execute(
            select(AdvanceRule).where(
                AdvanceRule.location_id == location_id,
                AdvanceRule.is_active.is_(True),
            )
        ).scalars()
    )


def _active_disallowed_ranges(db: Session, location_id: int) -> list[DisallowedRange]:
    """Load a branch's active disallowed time ranges as pure value objects."""
    rows = db.execute(
        select(LocationDisallowedTime).where(
            LocationDisallowedTime.location_id == location_id,
            LocationDisallowedTime.is_active.is_(True),
        )
    ).scalars()
    return [
        DisallowedRange(
            start=r.start_time,
            end=r.end_time,
            max_duration_minutes=r.max_duration_minutes,
        )
        for r in rows
    ]


def _enforce_booking_time(
    db: Session,
    *,
    location: Location,
    booking_date: date,
    start: time | None,
    duration_minutes: int | None,
    actor: ActorKind,
    staff_edit_grace_minutes: int = 0,
    override_disallowed: bool = False,
) -> None:
    """Run the time-rule pipeline for a booking (skips legacy slots w/o times).

    ``staff_edit_grace_minutes`` (default 0) lets the EDIT path grant STAFF a
    window to act on a booking during/just-after its slot; create/preview pass 0
    so a brand-new booking can't be placed in a past slot by staff.

    Admin-configured disallowed time ranges (R10) are enforced here: a customer
    is always blocked from a disallowed window; an admin is blocked too unless
    ``override_disallowed`` is set (mirrors how other time rules exempt admins).
    """
    if start is None or duration_minutes is None:
        return
    # Disallowed-range check. PUBLIC/STAFF are always subject; ADMIN may override.
    if not (actor is ActorKind.ADMIN and override_disallowed):
        ranges = _active_disallowed_ranges(db, location.id)
        if is_time_disallowed(ranges, start, duration_minutes):
            raise ValidationFailedError(
                "This time is not available for booking at this branch."
            )
    hours = LocationHours(
        opens_at=location.opens_at,
        closes_at=location.closes_at,
        last_online_booking_start=location.last_online_booking_start,
        allow_late_booking=location.allow_late_booking,
    )
    validate_booking_time(
        hours=hours,
        booking_date=booking_date,
        start=start,
        duration_minutes=duration_minutes,
        actor=actor,
        staff_edit_grace_minutes=staff_edit_grace_minutes,
    )


def _check_extra_time_allowed(
    location: Location, actor: CurrentUser, extra_minutes: int, extra_price_paise: int
) -> None:
    """Extra time is for admins and receptionists, on open-booking branches only.

    No-op when neither extra minutes nor an extra price is set. A price without
    minutes is rejected, since it would charge for time that is not held.
    """
    if extra_minutes == 0 and extra_price_paise == 0:
        return
    if actor.role not in EXTRA_TIME_ACCESS:
        raise ForbiddenError("Only an admin or receptionist can add extra time.")
    if location.booking_mode != "open":
        raise ValidationFailedError(
            "Extra time is only available for open-booking branches."
        )
    if extra_minutes == 0:
        raise ValidationFailedError("An extra time price needs extra minutes.")


def _assert_no_overlap(
    db: Session,
    *,
    location_id: int,
    plan_id: int,
    booking_date: date,
    start: time | None,
    duration_minutes: int | None,
    exclude_booking_id: int | None = None,
) -> None:
    """Pre-check: raise SlotUnavailableError if the window overlaps an active one.

    The DB exclusion constraint is the authoritative backstop under concurrency;
    this gives a clean 409 before the INSERT. Legacy bookings without times are
    ignored (they are handled by the retrofit before constraints are enabled).
    """
    if start is None or duration_minutes is None:
        return
    buffer = settings.CLEANING_BUFFER_MINUTES
    window = occupied_window(booking_date, start, duration_minutes, buffer)
    rows = db.execute(
        select(
            Booking.id,
            Booking.start_time,
            Booking.duration_minutes,
            Booking.extra_minutes,
        ).where(
            Booking.location_id == location_id,
            Booking.plan_id == plan_id,
            Booking.booking_date == booking_date,
            Booking.status.in_(("pending", "accepted")),
            Booking.start_time.is_not(None),
            Booking.duration_minutes.is_not(None),
        )
    ).all()
    for bid, b_start, b_dur, b_extra in rows:
        if exclude_booking_id is not None and bid == exclude_booking_id:
            continue
        # The other booking holds its priced duration plus any extra time.
        other = occupied_window(booking_date, b_start, b_dur + b_extra, buffer)
        if window.overlaps(other):
            raise SlotUnavailableError()


@dataclass(frozen=True)
class _ConstraintCheck:
    is_slot_conflict: bool
    is_reference_conflict: bool


def _classify_integrity_error(exc: IntegrityError) -> _ConstraintCheck:
    detail = str(getattr(exc, "orig", exc))
    return _ConstraintCheck(
        # The overlap exclusion constraint (migration B) is the range-aware
        # successor to the old uq_bookings_active_slot unique index; either name
        # signals the slot/window is already taken.
        is_slot_conflict=(
            "excl_bookings_active_overlap" in detail
            or "uq_bookings_active_slot" in detail
        ),
        is_reference_conflict="booking_reference" in detail,
    )


def _add_booking_items(db: Session, booking_id: int, lines: list[AddonLine]) -> None:
    """Persist add-on lines, carrying quantity + cake weight snapshots.

    price_paise stores the FULL line amount (so existing readers keep working),
    while quantity/weight_half_kg are persisted for round-tripping the edit form.
    The standalone LED line (kind='led', item_id=None) is NOT persisted: the
    booking_items kind CHECK only allows cake|decor|combo, so LED text lives on
    bookings.led_name instead.
    """
    for line in lines:
        if line.kind == "led":
            continue
        db.add(
            BookingItem(
                booking_id=booking_id,
                kind=line.kind,
                item_id=line.item_id,
                name_snapshot=line.name_snapshot,
                price_paise=line.amount_paise,
                quantity=line.quantity,
                weight_half_kg=line.weight_half_kg,
            )
        )


def _resolve_coupon(
    db: Session,
    *,
    coupon_code: str | None,
    location_id: int,
    pre_coupon_total: int,
    phone: str | None,
    booking_id: int | None,
    booking_date: date | None,
) -> tuple[ValidatedCoupon | None, Coupon | None]:
    """Resolve + validate a coupon code (no writes).

    Returns (ValidatedCoupon, Coupon row) on success, or (None, None) when no
    coupon code was supplied. ``customer_key`` is the booking's Normalized_Phone
    (the phone is already validated as normalizable at the schema layer); when a
    preview carries no phone, the key is "" and simply matches no prior usage.
    Raises CouponInvalidError / CouponNotApplicableError (422) on invalid codes
    or violated usage limits.
    """
    code = (coupon_code or "").strip()
    if not code:
        return None, None

    customer_key = normalize_indian_mobile(phone or "") or ""
    coupon_row = coupon_service.resolve_coupon_row(
        db, location_id=location_id, code=code
    )
    validated = coupon_service.resolve_and_validate(
        db,
        code,
        location_id=location_id,
        pre_coupon_total=pre_coupon_total,
        customer_key=customer_key,
        booking_id=booking_id,
        on=booking_date,
    )
    return validated, coupon_row


def create_customer_booking(
    db: Session,
    data: BookingCreate,
    *,
    request: RequestContext | None = None,
) -> CustomerBookingResult:
    """Create a pending customer booking request in a single transaction.

    Validates the request, computes the authoritative price (customer discount
    forced to 0), inserts the booking + add-on items + a 'created' audit event,
    then returns payment instructions from the payment provider. On a slot
    conflict raises SlotUnavailableError; on a reference collision retries with
    a fresh reference.
    """
    req = validate_booking_request(
        db,
        location_id=data.location_id,
        plan_id=data.plan_id,
        booking_date=data.booking_date,
        people=data.people,
        kids=data.kids,
        cake_id=data.cake_id,
        special_decor=data.special_decor,
        combos=data.combos,
        cake_weight_half_kg=data.cake_weight_half_kg,
        led_name=data.led_name,
    )
    location = db.get(Location, data.location_id)
    if location is None:
        raise ItemInvalidError("The selected location is not valid.")

    # Resolve the window by the branch's booking mode (slot vs open), then price
    # by its duration (R11). slot_id is None for open-mode bookings.
    window = resolve_booking_window(
        db,
        location,
        data.plan_id,
        slot_id=data.slot_id,
        start_time=data.start_time,
        duration_minutes=data.duration_minutes,
        booking_date=data.booking_date,
    )
    start_time = window.start_time
    duration_minutes = window.duration_minutes
    duration_pricing = resolve_duration_pricing(
        db, req.plan, duration_minutes, data.booking_date
    )

    # Customer self-service time rules (future-start, working-hours,
    # end-before-close, late cutoff), then an overlap pre-check for a clean 409.
    _enforce_booking_time(
        db,
        location=location,
        booking_date=data.booking_date,
        start=start_time,
        duration_minutes=duration_minutes,
        actor=ActorKind.PUBLIC,
    )
    # A customer starting a new booking gives up the online hold they were paying
    # for (when that is safe), so they can re-pick the same slot and never block two.
    from app.services import payment_gateway as gateway_service  # lazy: avoids a cycle

    if data.replaces_token:
        gateway_service.release_for_replacement(db, data.replaces_token)
    _assert_no_overlap(
        db,
        location_id=data.location_id,
        plan_id=data.plan_id,
        booking_date=data.booking_date,
        start=start_time,
        duration_minutes=duration_minutes,
    )

    # Two-pass coupon: price once with no coupon to get the pre-coupon total
    # (the min-order check reads it), validate the coupon against that total,
    # then re-price with the validated coupon for the final breakdown.
    pass1 = compute_booking_price(
        req, is_customer=True, coupon=None,
        base_price_paise=duration_pricing.price_paise,
    )
    validated, coupon_row = _resolve_coupon(
        db,
        coupon_code=data.coupon_code,
        location_id=data.location_id,
        pre_coupon_total=pass1.total_paise,
        phone=data.phone,
        booking_id=None,
        booking_date=data.booking_date,
    )
    price = compute_booking_price(
        req, is_customer=True, coupon=validated,
        base_price_paise=duration_pricing.price_paise,
        advance_rules=_active_advance_rules(db, data.location_id),
    )

    public_token = secrets.token_urlsafe(12)
    # Advance payable comes from the branch's threshold rules against the final
    # total (compute_booking_price), falling back to the plan's advance.
    advance_paise = price.advance_paise
    manual_advance_paise = advance_paise
    final_reference = ""
    lead_event_id: str | None = None

    # Online payment: a branch mapped to a gateway account takes the advance
    # online (server-computed amount) and holds the slot for GATEWAY_HOLD_MINUTES.
    account_key = get_payment_config().account_key_for_branch(location.slug)
    use_gateway = (
        not get_payment_config().get(account_key).is_manual and price.total_paise > 0
    )
    hold_expires_at: datetime | None = None
    if use_gateway:
        advance_paise = gateway_service.online_advance_paise(price.total_paise, advance_paise)
        hold_expires_at = datetime.now(UTC) + timedelta(minutes=settings.GATEWAY_HOLD_MINUTES)

    for _ in range(_MAX_REFERENCE_ATTEMPTS):
        booking_reference = generate_reference(location, data.booking_date)
        booking = Booking(
            booking_reference=booking_reference,
            public_token=public_token,
            location_id=data.location_id,
            plan_id=data.plan_id,
            slot_id=window.slot_id,
            booking_date=data.booking_date,
            start_time=start_time,
            duration_minutes=duration_minutes,
            booking_name=data.booking_name,
            email=data.email,
            phone=data.phone,
            special_person_name=data.special_person_name,
            name_on_cake=data.name_on_cake,
            message=data.message,
            led_name=data.led_name,
            people=data.people,
            kids=data.kids,
            occasion_id=data.occasion_id,
            plan_price_paise=price.plan_price_paise,
            extra_guest_paise=price.extra_guest_paise,
            subtotal_paise=price.subtotal_paise,
            discount_paise=price.discount_paise,
            food_paise=price.food_paise,
            other_paise=price.other_paise,
            cleaning_paise=price.cleaning_paise,
            coupon_code=price.coupon_code,
            coupon_discount_paise=price.coupon_discount_paise,
            total_paise=price.total_paise,
            advance_paise=advance_paise,
            payment_mode="gateway" if use_gateway else "manual",
            hold_expires_at=hold_expires_at,
            status="pending",
        )
        db.add(booking)
        try:
            db.flush()
            _add_booking_items(db, booking.id, price.addon_lines)
            if validated is not None and coupon_row is not None:
                coupon_service.record_redemption(
                    db,
                    coupon_row,
                    booking_id=booking.id,
                    customer_key=normalize_indian_mobile(data.phone or "") or "",
                    discount_paise=price.coupon_discount_paise,
                )
            write_booking_event(
                db,
                booking.id,
                "created",
                new_value={
                    "status": "pending",
                    "total_paise": price.total_paise,
                    "people": data.people,
                },
            )
            # Lead CRM: link this request to its lead (savepoint; never fails
            # the booking). Re-runs on a reference-collision retry.
            leads_service.link_public_booking(db, booking, data.lead_token)
            # Meta ads: mark this as a website booking and queue its Lead (once
            # per person). Savepoint, fail-open; rolled back with a 409.
            lead_event_id = meta_tracking.track_booking_request(
                db, booking, meta=data.meta, request=request
            )
            final_reference = booking_reference
            booking_id = booking.id
            db.commit()
            break
        except IntegrityError as exc:
            db.rollback()
            check = _classify_integrity_error(exc)
            if check.is_slot_conflict:
                raise SlotUnavailableError() from exc
            if check.is_reference_conflict:
                continue  # regenerate reference and retry
            raise
    else:  # pragma: no cover - exhausting 5 unique references is astronomically unlikely
        raise ItemInvalidError("Could not allocate a unique booking reference.")

    if use_gateway:
        try:
            checkout = gateway_service.start_checkout(db, booking_id)
        except (GatewayUnavailableError, GatewayRejectedError):
            db.rollback()
            _fall_back_to_manual(db, booking_id, manual_advance_paise)
            advance_paise = manual_advance_paise
            gateway_unavailable = True
        else:
            return CustomerBookingResult(
                booking_token=public_token,
                advance_paise=advance_paise,
                payment_instructions="",
                payment_mode="gateway",
                payment_session_id=checkout.payment_session_id,
                gateway_mode=checkout.mode,
                online_amount_paise=checkout.amount_paise,
                hold_expires_at=checkout.expires_at,
                lead_event_id=lead_event_id,
            )
    else:
        gateway_unavailable = False

    manual_order = get_payment_provider(MANUAL_ACCOUNT).create_order(
        OrderRequest(
            provider_order_id=f"{final_reference}-1",
            booking_reference=final_reference,
            amount_paise=advance_paise,
        )
    )
    return CustomerBookingResult(
        booking_token=public_token,
        advance_paise=advance_paise,
        payment_instructions=manual_order.instructions or "",
        gateway_unavailable=gateway_unavailable,
        lead_event_id=lead_event_id,
    )


def _fall_back_to_manual(db: Session, booking_id: int, manual_advance_paise: int) -> None:
    """The gateway could not start: keep the booking as a normal manual request.

    The slot stays held (pending); the manual hold clock (PENDING_HOLD_MINUTES from
    creation) takes over and staff accept it after seeing the UPI advance.
    """
    booking = db.get(Booking, booking_id)
    if booking is None or booking.status != "pending":
        return
    booking.payment_mode = "manual"
    booking.hold_expires_at = None
    booking.advance_paise = manual_advance_paise
    write_booking_event(
        db,
        booking.id,
        "edited",
        new_value={"payment_mode": "manual", "reason": "gateway unavailable"},
    )
    db.commit()


def get_booking_by_token(db: Session, public_token: str) -> Booking:
    """Return a booking by its public token, or raise NotFoundError."""
    booking = db.execute(
        select(Booking).where(Booking.public_token == public_token)
    ).scalar_one_or_none()
    if booking is None:
        raise NotFoundError("Booking not found.")
    return booking


def _money_snapshot(booking: Booking) -> dict:
    """Capture the booking's status + money fields for an audit event value."""
    return {
        "status": booking.status,
        "people": booking.people,
        "subtotal_paise": booking.subtotal_paise,
        "discount_paise": booking.discount_paise,
        "food_paise": booking.food_paise,
        "other_paise": booking.other_paise,
        "cleaning_paise": booking.cleaning_paise,
        "extra_minutes": booking.extra_minutes,
        "extra_time_price_paise": booking.extra_time_price_paise,
        "total_paise": booking.total_paise,
    }


def create_admin_booking(
    db: Session, data: AdminBookingCreate, actor: CurrentUser
) -> Booking:
    """Create an admin booking (status='accepted') in a single transaction.

    Validates the request, computes the authoritative price with admin discount,
    inserts the booking + add-on items + a 'created' audit event. No payment
    provider call. Slot conflicts raise SlotUnavailableError; reference
    collisions regenerate and retry.
    """
    assert_location_access(actor, data.location_id)
    if data.lead_id is not None:
        # Booking created from a lead: refuse up front if the lead can't take it.
        leads_service.validate_admin_lead(db, data.lead_id, data.location_id, actor)
    req = validate_booking_request(
        db,
        location_id=data.location_id,
        plan_id=data.plan_id,
        booking_date=data.booking_date,
        people=data.people,
        kids=data.kids,
        cake_id=data.cake_id,
        special_decor=data.special_decor,
        combos=data.combos,
        cake_weight_half_kg=data.cake_weight_half_kg,
        led_name=data.led_name,
        # Admin/staff create: allow exceeding the plan's max people (walk-in
        # groups booked at the venue). Customer create keeps the cap.
        allow_exceed_max=True,
        # Staff may add 'admin_only' decor; customers never can.
        allow_admin_only=True,
    )

    location = db.get(Location, data.location_id)
    if location is None:
        raise ItemInvalidError("The selected location is not valid.")

    # Resolve the window by booking mode (slot vs open), then price by duration.
    window = resolve_booking_window(
        db,
        location,
        data.plan_id,
        slot_id=data.slot_id,
        start_time=data.start_time,
        duration_minutes=data.duration_minutes,
        booking_date=data.booking_date,
    )
    start_time = window.start_time
    duration_minutes = window.duration_minutes
    duration_pricing = resolve_duration_pricing(
        db, req.plan, duration_minutes, data.booking_date
    )
    # Admin-only extra time on open-mode bookings. It lengthens the held window
    # (time rules + overlap) but not the priced duration.
    _check_extra_time_allowed(
        location, actor, data.extra_minutes, data.extra_time_price_paise
    )
    held_minutes = duration_minutes + data.extra_minutes

    # Admin is exempt from future-start / late-cutoff / end-before-close, but
    # working-hours still apply. Admin create also overrides disallowed-time
    # ranges (staff may deliberately book a blocked window at the venue).
    # Overlap pre-check gives a clean 409.
    _enforce_booking_time(
        db,
        location=location,
        booking_date=data.booking_date,
        start=start_time,
        duration_minutes=held_minutes,
        actor=ActorKind.ADMIN,
        override_disallowed=True,
    )
    _assert_no_overlap(
        db,
        location_id=data.location_id,
        plan_id=data.plan_id,
        booking_date=data.booking_date,
        start=start_time,
        duration_minutes=held_minutes,
    )

    # Two-pass coupon (see create_customer_booking) with admin money fields.
    pass1 = compute_booking_price(
        req,
        discount_paise=data.discount_paise,
        food_paise=data.food_paise,
        other_paise=data.other_paise,
        cleaning_paise=data.cleaning_paise,
        extra_time_price_paise=data.extra_time_price_paise,
        is_customer=False,
        coupon=None,
        base_price_paise=duration_pricing.price_paise,
    )
    validated, coupon_row = _resolve_coupon(
        db,
        coupon_code=data.coupon_code,
        location_id=data.location_id,
        pre_coupon_total=pass1.total_paise,
        phone=data.phone,
        booking_id=None,
        booking_date=data.booking_date,
    )
    price = compute_booking_price(
        req,
        discount_paise=data.discount_paise,
        food_paise=data.food_paise,
        other_paise=data.other_paise,
        cleaning_paise=data.cleaning_paise,
        extra_time_price_paise=data.extra_time_price_paise,
        is_customer=False,
        coupon=validated,
        base_price_paise=duration_pricing.price_paise,
        advance_rules=_active_advance_rules(db, data.location_id),
    )

    public_token = secrets.token_urlsafe(12)

    for _ in range(_MAX_REFERENCE_ATTEMPTS):
        booking = Booking(
            booking_reference=generate_reference(location, data.booking_date),
            public_token=public_token,
            location_id=data.location_id,
            plan_id=data.plan_id,
            slot_id=window.slot_id,
            booking_date=data.booking_date,
            start_time=start_time,
            duration_minutes=duration_minutes,
            extra_minutes=data.extra_minutes,
            extra_time_price_paise=price.extra_time_price_paise,
            booking_name=data.booking_name,
            email=data.email,
            phone=data.phone,
            special_person_name=data.special_person_name,
            name_on_cake=data.name_on_cake,
            message=data.message,
            led_name=data.led_name,
            people=data.people,
            kids=data.kids,
            occasion_id=data.occasion_id,
            plan_price_paise=price.plan_price_paise,
            extra_guest_paise=price.extra_guest_paise,
            subtotal_paise=price.subtotal_paise,
            discount_paise=price.discount_paise,
            food_paise=price.food_paise,
            other_paise=price.other_paise,
            cleaning_paise=price.cleaning_paise,
            coupon_code=price.coupon_code,
            coupon_discount_paise=price.coupon_discount_paise,
            total_paise=price.total_paise,
            advance_paise=price.advance_paise,
            status="accepted",
            crm_user_id=actor.id,
        )
        db.add(booking)
        try:
            db.flush()
            _add_booking_items(db, booking.id, price.addon_lines)
            if validated is not None and coupon_row is not None:
                coupon_service.record_redemption(
                    db,
                    coupon_row,
                    booking_id=booking.id,
                    customer_key=normalize_indian_mobile(data.phone or "") or "",
                    discount_paise=price.coupon_discount_paise,
                )
            write_booking_event(
                db,
                booking.id,
                "created",
                actor_user_id=actor.id,
                new_value={
                    "status": "accepted",
                    "total_paise": price.total_paise,
                    "people": data.people,
                    # Audit extra time only when used, keeping other events lean.
                    **(
                        {
                            "extra_minutes": data.extra_minutes,
                            "extra_time_price_paise": price.extra_time_price_paise,
                        }
                        if data.extra_minutes
                        else {}
                    ),
                },
            )
            # Optional advance recorded at creation. Insert the ledger row +
            # audit event directly in THIS open transaction (do NOT call
            # payments_service.record_payment — it commits mid-transaction). A
            # later IntegrityError rolls this back atomically with the booking.
            # Overpayment is allowed, so there is no total check.
            if data.advance_amount_paise is not None:
                # The schema guarantees a channel and a method that matches it.
                method = data.advance_method or "cash"
                db.add(
                    Payment(
                        booking_id=booking.id,
                        method=method,
                        channel=data.advance_channel,
                        amount_paise=data.advance_amount_paise,
                        recorded_by_user_id=actor.id,
                        provider=None,
                        provider_ref=None,
                        note="Advance recorded at booking creation",
                    )
                )
                write_booking_event(
                    db,
                    booking.id,
                    "payment_recorded",
                    actor_user_id=actor.id,
                    new_value={
                        "method": method,
                        "channel": data.advance_channel,
                        "amount_paise": data.advance_amount_paise,
                    },
                )
            if data.lead_id is not None:
                leads_service.link_admin_booking(db, booking, data.lead_id, actor)
            db.commit()
            db.refresh(booking)
            return booking
        except IntegrityError as exc:
            db.rollback()
            check = _classify_integrity_error(exc)
            if check.is_slot_conflict:
                raise SlotUnavailableError() from exc
            if check.is_reference_conflict:
                continue  # regenerate reference and retry
            raise
    # pragma: no cover - exhausting 5 unique references is astronomically unlikely
    raise ItemInvalidError("Could not allocate a unique booking reference.")


def _load_booking_for_actor(db: Session, booking_id: int, actor: CurrentUser) -> Booking:
    """Load a booking (NotFound if missing) and enforce location access."""
    booking = db.get(Booking, booking_id)
    if booking is None:
        raise NotFoundError("Booking not found.")
    assert_location_access(actor, booking.location_id)
    return booking


def update_booking(
    db: Session, booking_id: int, data: BookingUpdate, actor: CurrentUser
) -> Booking:
    """Edit a booking: re-validate + re-price when items/people change.

    Captures an old snapshot, applies scalar updates, replaces booking_items
    when the priced inputs change, and writes an 'edited' audit event, all in a
    single transaction.
    """
    booking = _load_booking_for_actor(db, booking_id, actor)

    # Editable-status gate (R7.6): only pending/accepted bookings may be edited.
    if booking.status not in ("pending", "accepted"):
        raise ValidationFailedError("Only pending or accepted bookings can be edited.")

    old_snapshot = _money_snapshot(booking)

    people = data.people if data.people is not None else booking.people
    kids = data.kids if data.kids is not None else booking.kids
    discount = data.discount_paise if data.discount_paise is not None else booking.discount_paise
    food = data.food_paise if data.food_paise is not None else booking.food_paise
    other = data.other_paise if data.other_paise is not None else booking.other_paise
    cleaning = data.cleaning_paise if data.cleaning_paise is not None else booking.cleaning_paise

    # Extra time (open mode, admin only). None = unchanged; 0 clears it.
    extra_minutes = (
        data.extra_minutes if data.extra_minutes is not None else booking.extra_minutes
    )
    extra_price = (
        data.extra_time_price_paise
        if data.extra_time_price_paise is not None
        else booking.extra_time_price_paise
    )
    extra_changed = (
        extra_minutes != booking.extra_minutes
        or extra_price != booking.extra_time_price_paise
    )
    if extra_changed:
        if actor.role not in EXTRA_TIME_ACCESS:
            raise ForbiddenError(
                "Only an admin or receptionist can change a booking's extra time."
            )
        extra_location = db.get(Location, booking.location_id)
        if extra_location is None:
            raise ItemInvalidError("The booking's location is no longer valid.")
        _check_extra_time_allowed(extra_location, actor, extra_minutes, extra_price)

    # PATCH None=unchanged conventions.
    #   led_name: None -> reuse booking.led_name; "" -> clear.
    led_name = booking.led_name if data.led_name is None else data.led_name
    #   coupon_code: None -> reuse booking.coupon_code; "" -> remove the coupon.
    coupon_code = booking.coupon_code if data.coupon_code is None else data.coupon_code
    #   effective phone used for the coupon customer_key.
    effective_phone = data.phone if data.phone is not None else booking.phone

    # Date and/or window edit.
    #   - Changing the booking_date REQUIRES the caller to re-select the window
    #     for the new date (slot_id in slot mode, or start_time + duration in open
    #     mode); the time is not carried over silently.
    #   - For a slot-mode booking, the window comes from the (re-)selected slot; a
    #     raw start/duration is rejected.
    #   - For an open-mode booking, start_time/duration_minutes set the window.
    # Availability (time rules + overlap, excluding this booking) is re-checked
    # against the effective date; a conflict raises SlotUnavailableError (409).
    #   - Changing the plan (same branch) moves the booking to another room, so the
    #     window is re-resolved against the NEW plan: a slot must be re-picked in
    #     slot mode (slots belong to one plan), and in open mode the duration must
    #     be offered by the new plan. Overlap is checked on the new plan's
    #     calendar, since each plan holds its own bookings.
    old_plan_id = booking.plan_id
    plan_id = data.plan_id if data.plan_id is not None else old_plan_id
    plan_changed = plan_id != old_plan_id
    date_changed = (
        data.booking_date is not None and data.booking_date != booking.booking_date
    )
    window_changed = (
        data.slot_id is not None
        or data.start_time is not None
        or data.duration_minutes is not None
        or extra_changed
    )
    if date_changed or window_changed or plan_changed:
        location = db.get(Location, booking.location_id)
        if location is None:
            raise ItemInvalidError("The booking's location is no longer valid.")
        effective_date = (
            data.booking_date if data.booking_date is not None else booking.booking_date
        )
        if plan_changed:
            # Same branch, active, and valid on the booking date (else 422).
            _load_valid_plan(db, booking.location_id, plan_id, effective_date)
        # Admins may edit bookings on a past date (e.g. correcting a completed
        # booking); staff and the future-start grace keep them on current/future
        # dates. Mirrors the `override_disallowed=actor.role == "admin"` pattern.
        if actor.role != "admin" and effective_date < _today_ist():
            raise BookingDateInPastError()

        is_slot_mode = location.booking_mode != "open"
        if is_slot_mode:
            # On a date change the prior slot_id no longer implies availability;
            # the caller must re-pick a slot for the new date.
            new_slot_id = data.slot_id if data.slot_id is not None else booking.slot_id
            if plan_changed and data.slot_id is None:
                # The old slot belongs to the old plan, so it can't be carried over.
                raise ValidationFailedError(
                    "Changing the plan requires selecting a slot for the new plan."
                )
            if date_changed and data.slot_id is None:
                raise ValidationFailedError(
                    "Changing the date requires re-selecting a slot for the new date."
                )
            if new_slot_id is None:
                raise ValidationFailedError("A slot must be selected for this branch.")
            resolved = resolve_booking_window(
                db,
                location,
                plan_id,
                slot_id=new_slot_id,
                start_time=None,
                duration_minutes=None,
                booking_date=effective_date,
            )
        else:
            new_start = (
                data.start_time if data.start_time is not None else booking.start_time
            )
            new_duration = (
                data.duration_minutes
                if data.duration_minutes is not None
                else booking.duration_minutes
            )
            resolved = resolve_booking_window(
                db,
                location,
                plan_id,
                slot_id=None,
                start_time=new_start,
                duration_minutes=new_duration,
                booking_date=effective_date,
            )

        actor_kind = ActorKind.ADMIN if actor.role == "admin" else ActorKind.STAFF
        # Edit path: give STAFF a grace window so they can update add-ons during
        # and shortly after a running slot (e.g. party popper / food added at the
        # venue). Admin is fully exempt; this only relaxes STAFF's future-start.
        # Admins may also edit into a disallowed window (override); staff are
        # still subject to disallowed ranges.
        _enforce_booking_time(
            db,
            location=location,
            booking_date=effective_date,
            start=resolved.start_time,
            duration_minutes=resolved.duration_minutes + extra_minutes,
            actor=actor_kind,
            staff_edit_grace_minutes=STAFF_EDIT_GRACE_MINUTES,
            override_disallowed=actor.role == "admin",
        )
        _assert_no_overlap(
            db,
            location_id=booking.location_id,
            plan_id=plan_id,
            booking_date=effective_date,
            start=resolved.start_time,
            duration_minutes=resolved.duration_minutes + extra_minutes,
            exclude_booking_id=booking.id,
        )
        booking.plan_id = plan_id
        booking.booking_date = effective_date
        booking.slot_id = resolved.slot_id
        booking.start_time = resolved.start_time
        booking.duration_minutes = resolved.duration_minutes
        booking.extra_minutes = extra_minutes

    reprice = (
        window_changed
        or date_changed
        or plan_changed
        or data.people is not None
        or data.kids is not None
        or data.cake_id is not None
        or data.special_decor is not None
        or data.combos is not None
        or data.cake_weight_half_kg is not None
        or data.led_name is not None
        or data.coupon_code is not None
        or data.discount_paise is not None
        or data.food_paise is not None
        or data.other_paise is not None
        or data.cleaning_paise is not None
        or extra_changed
    )

    if reprice:
        # Rebuild current selections from existing booking_items so omitted list
        # fields keep their current value (quantities + cake weight included).
        current_items = db.execute(
            select(BookingItem).where(BookingItem.booking_id == booking.id)
        ).scalars()
        current_cake_id: int | None = None
        current_cake_weight: int | None = None
        current_decor: list[DecorSelectionIn] = []
        current_combos: list[ComboSelectionIn] = []
        for item in current_items:
            if item.item_id is None:
                continue
            if item.kind == "cake":
                current_cake_id = item.item_id
                current_cake_weight = item.weight_half_kg
            elif item.kind == "decor":
                current_decor.append(
                    DecorSelectionIn(id=item.item_id, quantity=item.quantity)
                )
            elif item.kind == "combo":
                current_combos.append(ComboSelectionIn(id=item.item_id))

        # None = keep the current cake; 0 = remove it; otherwise use the new one.
        if data.cake_id is None:
            cake_id = current_cake_id
        else:
            cake_id = data.cake_id or None
        special_decor = (
            data.special_decor if data.special_decor is not None else current_decor
        )
        combos = data.combos if data.combos is not None else current_combos
        # Cake weight: None -> reuse the current cake line weight (or 1).
        cake_weight_half_kg = (
            data.cake_weight_half_kg
            if data.cake_weight_half_kg is not None
            else (current_cake_weight or 1)
        )

        req = validate_booking_request(
            db,
            location_id=booking.location_id,
            plan_id=plan_id,
            booking_date=booking.booking_date,
            people=people,
            kids=kids,
            cake_id=cake_id,
            special_decor=special_decor,
            combos=combos,
            cake_weight_half_kg=cake_weight_half_kg,
            led_name=led_name,
            # Admin/staff edit: allow exceeding the plan's max people.
            allow_exceed_max=True,
            # Admins may edit a past/completed booking; staff stay bound by the
            # past-date guard (mirrors the window-level guard above).
            allow_past_date=actor.role == "admin",
            allow_admin_only=True,
        )
        # Re-price against the booking's (possibly just-updated) duration base.
        duration_pricing = resolve_duration_pricing(
            db, req.plan, booking.duration_minutes, booking.booking_date
        )
        # Two-pass coupon; booking_id excludes this booking's own prior redemption.
        pass1 = compute_booking_price(
            req,
            discount_paise=discount,
            food_paise=food,
            other_paise=other,
            cleaning_paise=cleaning,
            extra_time_price_paise=extra_price,
            is_customer=False,
            coupon=None,
            base_price_paise=duration_pricing.price_paise,
        )
        validated, coupon_row = _resolve_coupon(
            db,
            coupon_code=coupon_code,
            location_id=booking.location_id,
            pre_coupon_total=pass1.total_paise,
            phone=effective_phone,
            booking_id=booking.id,
            booking_date=booking.booking_date,
        )
        price = compute_booking_price(
            req,
            discount_paise=discount,
            food_paise=food,
            other_paise=other,
            cleaning_paise=cleaning,
            extra_time_price_paise=extra_price,
            is_customer=False,
            coupon=validated,
            base_price_paise=duration_pricing.price_paise,
            advance_rules=_active_advance_rules(db, booking.location_id),
        )
        db.execute(
            BookingItem.__table__.delete().where(BookingItem.booking_id == booking.id)
        )
        _add_booking_items(db, booking.id, price.addon_lines)

        booking.people = people
        booking.kids = kids
        booking.led_name = led_name
        booking.plan_price_paise = price.plan_price_paise
        booking.extra_guest_paise = price.extra_guest_paise
        booking.subtotal_paise = price.subtotal_paise
        booking.discount_paise = price.discount_paise
        booking.food_paise = price.food_paise
        booking.other_paise = price.other_paise
        booking.cleaning_paise = price.cleaning_paise
        booking.extra_time_price_paise = price.extra_time_price_paise
        booking.coupon_code = price.coupon_code
        booking.coupon_discount_paise = price.coupon_discount_paise
        booking.total_paise = price.total_paise
        # Re-resolve the advance from the branch's rules against the new total.
        booking.advance_paise = price.advance_paise

        # Keep the redemption ledger consistent with the final coupon state.
        if validated is not None and coupon_row is not None:
            coupon_service.record_redemption(
                db,
                coupon_row,
                booking_id=booking.id,
                customer_key=normalize_indian_mobile(effective_phone or "") or "",
                discount_paise=price.coupon_discount_paise,
            )
        else:
            # No coupon applies after the edit: free any prior usage.
            db.execute(
                delete(CouponRedemption).where(
                    CouponRedemption.booking_id == booking.id
                )
            )

    if data.occasion_id is not None:
        # 0 = remove the occasion (a real id is always >= 1).
        booking.occasion_id = data.occasion_id or None
    if data.booking_name is not None:
        booking.booking_name = data.booking_name
    if data.phone is not None:
        booking.phone = data.phone
    if data.email is not None:
        booking.email = data.email
    if data.special_person_name is not None:
        booking.special_person_name = data.special_person_name
    if data.name_on_cake is not None:
        booking.name_on_cake = data.name_on_cake
    if data.message is not None:
        booking.message = data.message

    new_snapshot = _money_snapshot(booking)
    if plan_changed:
        # The money snapshot has no plan; record the move in the audit trail.
        old_snapshot = {**old_snapshot, "plan_id": old_plan_id}
        new_snapshot = {**new_snapshot, "plan_id": booking.plan_id}
    write_booking_event(
        db,
        booking.id,
        "edited",
        actor_user_id=actor.id,
        old_value=old_snapshot,
        new_value=new_snapshot,
    )
    try:
        db.commit()
    except IntegrityError as exc:
        # The DB exclusion constraint is the backstop if another booking took the
        # new plan's window between the pre-check and this commit.
        db.rollback()
        if _classify_integrity_error(exc).is_slot_conflict:
            raise SlotUnavailableError() from exc
        raise
    db.refresh(booking)
    return booking


def _breakdown_to_read(
    breakdown: PriceBreakdown, *, amount_paid_paise: int
) -> PriceBreakdownRead:
    """Map a pure PriceBreakdown to the API read schema with derived amounts."""
    return PriceBreakdownRead(
        plan_price_paise=breakdown.plan_price_paise,
        extra_guest_paise=breakdown.extra_guest_paise,
        kid_extra_guest_paise=breakdown.kid_extra_guest_paise,
        addon_lines=[
            AddonLineRead(
                kind=line.kind,
                item_id=line.item_id,
                name_snapshot=line.name_snapshot,
                unit_price_paise=line.unit_price_paise,
                quantity=line.quantity,
                weight_half_kg=line.weight_half_kg,
                amount_paise=line.amount_paise,
                combo_base_paise=line.combo_base_paise,
                cake_upgrade_paise=line.cake_upgrade_paise,
                led_upgrade_paise=line.led_upgrade_paise,
                absorbed_by_combo=line.absorbed_by_combo,
            )
            for line in breakdown.addon_lines
        ],
        subtotal_paise=breakdown.subtotal_paise,
        discount_paise=breakdown.discount_paise,
        food_paise=breakdown.food_paise,
        other_paise=breakdown.other_paise,
        cleaning_paise=breakdown.cleaning_paise,
        extra_time_price_paise=breakdown.extra_time_price_paise,
        coupon_code=breakdown.coupon_code,
        coupon_discount_paise=breakdown.coupon_discount_paise,
        total_paise=breakdown.total_paise,
        advance_paise=breakdown.advance_paise,
        amount_paid_paise=amount_paid_paise,
        amount_due_paise=breakdown.total_paise - amount_paid_paise,
    )


def preview_booking(
    db: Session,
    data: AdminPreviewRequest | PublicPreviewRequest,
    *,
    actor: CurrentUser | None = None,
    is_customer: bool,
) -> PriceBreakdownRead:
    """Compute an authoritative price breakdown without persisting anything.

    Runs the same validation + two-pass coupon flow as the save paths but never
    writes booking_items or a redemption row. Previews carry no phone, so the
    coupon customer_key is "" (matching no prior usage); when ``booking_id`` is
    present the edited booking's own redemption is excluded from limit checks.
    """
    is_admin = isinstance(data, AdminPreviewRequest)
    if is_admin and not is_customer:
        assert_location_access(actor, data.location_id)

    req = validate_booking_request(
        db,
        location_id=data.location_id,
        plan_id=data.plan_id,
        booking_date=data.booking_date,
        people=data.people,
        kids=data.kids,
        cake_id=data.cake_id,
        special_decor=data.special_decor,
        combos=data.combos,
        cake_weight_half_kg=data.cake_weight_half_kg,
        led_name=data.led_name,
        # Admin/staff previews may exceed the plan's max people (walk-in groups);
        # customer previews keep the cap so the preview matches what they can book.
        allow_exceed_max=not is_customer,
        allow_admin_only=not is_customer,
    )

    if is_admin and not is_customer:
        discount_paise = data.discount_paise
        food_paise = data.food_paise
        other_paise = data.other_paise
        cleaning_paise = data.cleaning_paise
        # Extra time only prices for admins/receptionists; staff previews ignore
        # it, matching what a staff save would reject.
        extra_time_price_paise = (
            data.extra_time_price_paise
            if actor is not None and actor.role in EXTRA_TIME_ACCESS
            else 0
        )
    else:
        discount_paise = food_paise = other_paise = cleaning_paise = 0
        extra_time_price_paise = 0

    # Resolve the window by booking mode, then the duration-specific base price
    # (R11). This also validates the mode/window for an open-mode preview.
    location = db.get(Location, data.location_id)
    if location is None:
        raise ItemInvalidError("The selected location is not valid.")
    window = resolve_booking_window(
        db,
        location,
        data.plan_id,
        slot_id=data.slot_id,
        start_time=data.start_time,
        duration_minutes=data.duration_minutes,
        booking_date=data.booking_date,
    )
    duration_minutes = window.duration_minutes
    duration_pricing = resolve_duration_pricing(
        db, req.plan, duration_minutes, data.booking_date
    )

    pass1 = compute_booking_price(
        req,
        discount_paise=discount_paise,
        food_paise=food_paise,
        other_paise=other_paise,
        cleaning_paise=cleaning_paise,
        extra_time_price_paise=extra_time_price_paise,
        is_customer=is_customer,
        coupon=None,
        base_price_paise=duration_pricing.price_paise,
    )
    booking_id = getattr(data, "booking_id", None)
    validated, _ = _resolve_coupon(
        db,
        coupon_code=data.coupon_code,
        location_id=data.location_id,
        pre_coupon_total=pass1.total_paise,
        phone=None,  # previews carry no phone -> customer_key ""
        booking_id=booking_id,
        booking_date=data.booking_date,
    )
    price = compute_booking_price(
        req,
        discount_paise=discount_paise,
        food_paise=food_paise,
        other_paise=other_paise,
        cleaning_paise=cleaning_paise,
        extra_time_price_paise=extra_time_price_paise,
        is_customer=is_customer,
        coupon=validated,
        base_price_paise=duration_pricing.price_paise,
        advance_rules=_active_advance_rules(db, data.location_id),
    )

    # Brand-new previews have no booking, so nothing is paid yet; an edit preview
    # derives the paid amount from the existing booking's ledger.
    paid = (
        payments_service.amount_paid_paise(db, booking_id)
        if booking_id is not None
        else 0
    )
    return _breakdown_to_read(price, amount_paid_paise=paid)


def accept_booking(
    db: Session, booking_id: int, *, override_advance: bool, actor: CurrentUser
) -> Booking:
    """Accept a pending booking; requires recorded advance unless admin override.

    The confirmation email is scheduled by the router via BackgroundTasks after
    this returns; the service only updates state and writes the audit event.
    """
    booking = _load_booking_for_actor(db, booking_id, actor)
    if booking.status != "pending":
        raise ValidationFailedError("Only pending bookings can be accepted.")

    paid = payments_service.amount_paid_paise(db, booking_id)
    if paid < booking.advance_paise and not (override_advance and actor.role == "admin"):
        raise AcceptRequiresAdvanceError()

    old_snapshot = {"status": booking.status}
    booking.status = "accepted"
    write_booking_event(
        db,
        booking.id,
        "accepted",
        actor_user_id=actor.id,
        old_value=old_snapshot,
        new_value={"status": "accepted"},
    )
    leads_service.on_booking_status_changed(db, booking, "accepted")
    db.commit()
    db.refresh(booking)
    return booking


def reject_booking(db: Session, booking_id: int, *, actor: CurrentUser) -> Booking:
    """Reject a booking and write a 'rejected' audit event."""
    booking = _load_booking_for_actor(db, booking_id, actor)
    old_snapshot = {"status": booking.status}
    booking.status = "rejected"
    write_booking_event(
        db,
        booking.id,
        "rejected",
        actor_user_id=actor.id,
        old_value=old_snapshot,
        new_value={"status": "rejected"},
    )
    leads_service.on_booking_status_changed(db, booking, "rejected")
    db.commit()
    db.refresh(booking)
    return booking


def review_booking(db: Session, booking_id: int, *, actor: CurrentUser) -> Booking:
    """Reinstate an EXPIRED booking back to 'pending' (admin-only).

    An expired booking has released its slot hold, so before reinstating we
    re-check that its window is still free; if another active booking now holds
    an overlapping window, this raises SlotUnavailableError (409) and the admin
    must edit the booking to a free slot/time afterwards. On success the booking
    returns to 'pending' and flows through the normal edit + accept path, and can
    expire again if not accepted within PENDING_HOLD_MINUTES.

    Writes an 'edited' audit event (the booking_events CHECK does not include a
    dedicated reinstate type; the old/new status is captured in the payload).
    """
    booking = _load_booking_for_actor(db, booking_id, actor)
    if booking.status != "expired":
        raise ValidationFailedError("Only an expired booking can be reviewed.")

    # The slot hold was freed on expiry; confirm the window is still available
    # (excluding this booking) before re-activating it.
    _assert_no_overlap(
        db,
        location_id=booking.location_id,
        plan_id=booking.plan_id,
        booking_date=booking.booking_date,
        start=booking.start_time,
        duration_minutes=(booking.duration_minutes or 0) + booking.extra_minutes,
        exclude_booking_id=booking.id,
    )

    booking.status = "pending"
    write_booking_event(
        db,
        booking.id,
        "edited",
        actor_user_id=actor.id,
        old_value={"status": "expired"},
        new_value={"status": "pending", "action": "reviewed"},
    )
    leads_service.on_booking_status_changed(db, booking, "pending")
    db.commit()
    db.refresh(booking)
    return booking


def cancel_booking(
    db: Session, booking_id: int, *, reason: str | None, actor: CurrentUser
) -> Booking:
    """Cancel a booking (admin-only), appending an optional reason to the message.

    Distinct from reject: cancellation is an admin action available at any time
    for a pending or accepted booking. It sets status to 'cancelled' (which, like
    rejected/expired, frees the slot via the active-slot index) and appends the
    reason — when provided — to the booking's ``message`` so the context is kept
    on the record. Writes a 'cancelled' audit event.
    """
    booking = _load_booking_for_actor(db, booking_id, actor)
    if booking.status not in ("pending", "accepted"):
        raise ValidationFailedError(
            "Only a pending or accepted booking can be cancelled."
        )

    cleaned_reason = (reason or "").strip()
    if cleaned_reason:
        prefix = f"{booking.message}\n" if booking.message else ""
        booking.message = f"{prefix}Cancelled: {cleaned_reason}"

    old_snapshot = {"status": booking.status}
    booking.status = "cancelled"
    write_booking_event(
        db,
        booking.id,
        "cancelled",
        actor_user_id=actor.id,
        old_value=old_snapshot,
        new_value={"status": "cancelled", "reason": cleaned_reason or None},
    )
    leads_service.on_booking_status_changed(db, booking, "cancelled")
    db.commit()
    db.refresh(booking)
    return booking


def list_booking_items(db: Session, booking_id: int) -> list[BookingItem]:
    """Return the add-on line items for a booking, oldest first."""
    return list(
        db.execute(
            select(BookingItem)
            .where(BookingItem.booking_id == booking_id)
            .order_by(BookingItem.id)
        ).scalars()
    )


def get_booking(db: Session, booking_id: int, actor: CurrentUser) -> Booking:
    """Load a single booking enforcing location access (NotFound if missing)."""
    return _load_booking_for_actor(db, booking_id, actor)


_SEARCH_FIELDS = frozenset(
    {"any", "customer_name", "phone", "booking_ref", "occasion_person", "name_on_cake"}
)
_MIN_SEARCH_LEN = 3
_MAX_PAGE = 200


def _phone_digits(value: str) -> str:
    """Reduce a phone string to national digits for matching.

    Strips non-digits and a leading ``91`` country code (e.g. ``+91 98765...`` ->
    ``98765...``) so a query typed with or without +91 matches a stored 10-digit
    number. Applied to BOTH the stored phone and the query so they normalise the
    same way. Indian mobiles are stored as 10 digits (no 91), so this only trims
    a user-typed country code.
    """
    digits = "".join(ch for ch in value if ch.isdigit())
    if digits.startswith("91") and len(digits) > 2:
        digits = digits[2:]
    return digits


def list_bookings(
    db: Session,
    actor: CurrentUser,
    *,
    location_id: int,
    on: date | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    status: str | None = None,
    q: str | None = None,
    search_in: str = "any",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Booking], int]:
    """Search/list bookings for a location, paginated. Returns (items, total).

    Includes both slot-mode and open-mode bookings (LEFT join on slot). Staff are
    restricted to their location, and to today and later (plus bookings that closed
    less than ``PAST_BOOKING_GRACE_HOURS`` ago) unless they may view past bookings
    (see ``can_view_past_bookings``). Rejected bookings are excluded unless
    a status filter is given explicitly. Text search (>=3 chars) matches the chosen field
    (or any field); phone is matched digits-only. Date: none=all, one=that day,
    both=inclusive range (swapped if reversed). Ordered newest-date first.
    """
    assert_location_access(actor, location_id)
    limit = max(1, min(int(limit), _MAX_PAGE))
    offset = max(0, int(offset))

    conds = [Booking.location_id == location_id]

    # Without past-booking access (anyone but an admin whose flag is off) the list
    # shows today and later, plus any booking that closed less than
    # PAST_BOOKING_GRACE_HOURS ago. It is one extra condition on top of any date
    # filter and the text search, so a past day, a range that starts in the past,
    # and "no dates at all" are all cut the same way.
    if not can_view_past_bookings(actor.role, actor.can_view_past_bookings):
        now = _now_ist().replace(tzinfo=None)  # IST wall clock, like booking_date
        cutoff = now - timedelta(hours=PAST_BOOKING_GRACE_HOURS)
        # The booking closes at its date + start time + length (+ extra time), which
        # can fall on the next day for a booking that runs past midnight.
        closes_at = (Booking.booking_date + Booking.start_time) + func.make_interval(
            0, 0, 0, 0, 0, Booking.duration_minutes + Booking.extra_minutes, type_=Interval
        )
        conds.append(
            or_(
                Booking.booking_date >= now.date(),
                closes_at >= cutoff,
                # No start time or length saved (old rows): fall back to the date.
                and_(
                    or_(Booking.start_time.is_(None), Booking.duration_minutes.is_(None)),
                    Booking.booking_date >= cutoff.date(),
                ),
            )
        )

    # Date range: legacy `on` maps to a single-day range when the new params are
    # unset; one bound = that day; both = inclusive (swap if reversed).
    lo, hi = date_from, date_to
    if lo is None and hi is None and on is not None:
        lo = hi = on
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    if lo is not None and hi is not None:
        conds.append(Booking.booking_date.between(lo, hi))
    elif lo is not None:
        conds.append(Booking.booking_date == lo)
    elif hi is not None:
        conds.append(Booking.booking_date == hi)

    if status is not None:
        conds.append(Booking.status == status)
    else:
        # Default list hides terminal non-active statuses; they remain reachable
        # by explicitly filtering on the status.
        conds.append(Booking.status.notin_(("rejected", "cancelled")))

    # Text search (ignored under the min length).
    term = (q or "").strip()
    if len(term) >= _MIN_SEARCH_LEN:
        field = search_in if search_in in _SEARCH_FIELDS else "any"
        like = f"%{term}%"
        name_c = Booking.booking_name.ilike(like)
        ref_c = Booking.booking_reference.ilike(like)
        occ_c = Booking.special_person_name.ilike(like)
        cake_c = Booking.name_on_cake.ilike(like)
        phone_digits = _phone_digits(term)
        phone_c = func.regexp_replace(Booking.phone, r"\D", "", "g").like(
            f"%{phone_digits}%"
        ) if phone_digits else false()
        if field == "customer_name":
            conds.append(name_c)
        elif field == "booking_ref":
            conds.append(ref_c)
        elif field == "occasion_person":
            conds.append(occ_c)
        elif field == "name_on_cake":
            conds.append(cake_c)
        elif field == "phone":
            conds.append(phone_c)
        else:  # any
            conds.append(or_(name_c, ref_c, occ_c, cake_c, phone_c))

    total = db.execute(
        select(func.count()).select_from(Booking).where(*conds)
    ).scalar_one()

    stmt = (
        select(Booking)
        .where(*conds)
        .order_by(Booking.booking_date.desc(), Booking.start_time, Booking.id)
        .limit(limit)
        .offset(offset)
    )
    return list(db.execute(stmt).scalars()), int(total)


def expire_cutoff(now: datetime) -> datetime:
    """Return the created_at cutoff: pending bookings older than this expire."""
    return now - timedelta(minutes=settings.PENDING_HOLD_MINUTES)


def expire_pending_bookings(db: Session) -> int:
    """Expire pending bookings older than PENDING_HOLD_MINUTES (idempotent).

    In one transaction, selects pending bookings created before the cutoff, sets
    them to 'expired', and writes one 'expired' audit event each. Returns the
    number of bookings expired. No payment columns are involved.
    """
    cutoff = expire_cutoff(datetime.now(tz=UTC))
    bookings = list(
        db.execute(
            select(Booking).where(
                Booking.status == "pending",
                Booking.payment_mode == "manual",
                Booking.created_at < cutoff,
            )
        ).scalars()
    )
    for booking in bookings:
        booking.status = "expired"
        write_booking_event(
            db,
            booking.id,
            "expired",
            old_value={"status": "pending"},
            new_value={"status": "expired"},
        )
        # One savepoint per booking, so a failing lead update never blocks
        # the batch.
        leads_service.on_booking_status_changed(db, booking, "expired")
    db.commit()
    return len(bookings)
