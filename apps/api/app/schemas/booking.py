"""Booking request/response schemas.

The client sends only IDs, quantities, and customer details. All money is
computed server-side; any client-sent totals are ignored. Email is a plain
string (no email-validator dependency added in Phase 1).

Contact-field rule (R22, R23): on booking create/edit, phone is required and
must normalize to a valid Indian mobile; email is optional.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.phone import normalize_indian_mobile
from app.schemas.meta_tracking import MetaIn, lenient_meta
from app.schemas.payment import (
    CHANNEL_DEFAULT_METHOD,
    ManualChannel,
    PaymentRead,
    check_cash_pairing,
)


def _validate_half_hour(value: time | None) -> time | None:
    """Window start must be on the hour or half-hour with zero seconds (or None)."""
    if value is None:
        return None
    if value.minute not in (0, 30) or value.second != 0 or value.microsecond != 0:
        raise ValueError("start_time must be on the hour or half-hour (e.g. 3:00 or 3:30).")
    return value


# --- Shared selection + breakdown schemas ---
class DecorSelectionIn(BaseModel):
    """One special-decor selection: an item id with a quantity (>= 1)."""

    id: int
    quantity: int = Field(ge=1)


class ComboSelectionIn(BaseModel):
    """One combo selection; combo quantity is always 1 (not accepted)."""

    id: int


class AddonLineRead(BaseModel):
    """One priced add-on line in a breakdown (cake/decor/combo/led)."""

    kind: str
    item_id: int | None
    name_snapshot: str
    unit_price_paise: int
    quantity: int
    weight_half_kg: int | None
    amount_paise: int
    combo_base_paise: int | None = None
    cake_upgrade_paise: int | None = None
    led_upgrade_paise: int | None = None
    # True for a cake line whose cost is already carried by a combo's cake
    # upgrade; such a line is 0-amount and should not be shown as its own
    # priced row in the summary.
    absorbed_by_combo: bool = False


class PriceBreakdownRead(BaseModel):
    """Full server-computed price breakdown (preview and detail)."""

    plan_price_paise: int
    extra_guest_paise: int
    # Kid-only portion of extra_guest_paise, so the UI can show a "Kids" line.
    kid_extra_guest_paise: int = 0
    addon_lines: list[AddonLineRead]
    subtotal_paise: int
    discount_paise: int
    food_paise: int
    other_paise: int
    cleaning_paise: int
    # Flat admin-entered charge for extra time (0 when none).
    extra_time_price_paise: int = 0
    coupon_code: str | None
    coupon_discount_paise: int
    total_paise: int
    # Server-resolved advance payable (threshold rules, else plan fallback).
    advance_paise: int = 0
    amount_paid_paise: int
    amount_due_paise: int


# --- Preview request schemas ---
class PreviewBase(BaseModel):
    """Shared preview request shape (compute, never persist).

    The booking window comes from EITHER a slot (`slot_id`, slot mode) OR a raw
    `start_time` + `duration_minutes` (open mode). The schema only enforces the
    structural rule that both cannot be supplied at once; which one is required
    is decided by the location's booking_mode in the service layer.
    """

    location_id: int
    plan_id: int
    slot_id: int | None = None
    start_time: time | None = None
    duration_minutes: int | None = Field(default=None, gt=0)
    booking_date: date
    people: int = Field(ge=1)  # adults (above 10 yrs)
    kids: int = Field(default=0, ge=0)  # kids (3-10 yrs)
    cake_id: int | None = None
    cake_weight_half_kg: int = Field(default=1, ge=1)
    special_decor: list[DecorSelectionIn] = Field(default_factory=list)
    combos: list[ComboSelectionIn] = Field(default_factory=list)
    led_name: str | None = None
    occasion_id: int | None = None
    coupon_code: str | None = None

    _check_start = field_validator("start_time")(_validate_half_hour)

    @model_validator(mode="after")
    def _not_both_slot_and_window(self) -> PreviewBase:
        if self.slot_id is not None and (
            self.start_time is not None or self.duration_minutes is not None
        ):
            raise ValueError(
                "Provide either slot_id (slot mode) or start_time + "
                "duration_minutes (open mode), not both."
            )
        return self


class AdminPreviewRequest(PreviewBase):
    """Admin preview: may include the admin money fields."""

    booking_id: int | None = None  # exclude own redemption when previewing an edit
    discount_paise: int = Field(default=0, ge=0)
    food_paise: int = Field(default=0, ge=0)
    other_paise: int = Field(default=0, ge=0)
    cleaning_paise: int = Field(default=0, ge=0)
    # Open mode only, admin only: minutes past the priced duration and the flat
    # price for them.
    extra_minutes: int = Field(default=0, ge=0, le=1440)
    extra_time_price_paise: int = Field(default=0, ge=0)


class PublicPreviewRequest(PreviewBase):
    """Public preview: no money fields; discount forced to 0 server-side."""

    pass


class BookingCreate(BaseModel):
    """Public customer booking request (IDs + details only, no money).

    Window source is slot_id (slot mode) OR start_time + duration_minutes (open
    mode); see PreviewBase for the structural rule. The location's booking_mode
    decides which is required (service layer).
    """

    location_id: int
    plan_id: int
    slot_id: int | None = None
    start_time: time | None = None
    duration_minutes: int | None = Field(default=None, gt=0)
    booking_date: date
    booking_name: str
    phone: str = Field(min_length=1)  # REQUIRED; validated as Indian mobile below
    email: str | None = None  # optional (was required)
    special_person_name: str | None = None
    name_on_cake: str | None = None
    message: str | None = None
    people: int = Field(ge=1)  # adults (above 10 yrs)
    kids: int = Field(default=0, ge=0)  # kids (3-10 yrs)
    occasion_id: int | None = None
    cake_id: int | None = None
    cake_weight_half_kg: int = Field(default=1, ge=1)
    special_decor: list[DecorSelectionIn] = Field(default_factory=list)
    combos: list[ComboSelectionIn] = Field(default_factory=list)
    led_name: str | None = None
    coupon_code: str | None = None
    # Lead CRM: token from wizard Step 1, links this request to its lead.
    lead_token: str | None = Field(default=None, max_length=64)
    # Token of a booking this browser was paying for. Starting a new booking gives
    # that hold up (when it is safe to), so a customer never blocks two slots.
    replaces_token: str | None = Field(default=None, max_length=64)
    # Meta ads: browser details for matching (optional; a bad value is dropped).
    meta: MetaIn | None = None

    _lenient_meta = field_validator("meta", mode="wrap")(lenient_meta)

    @field_validator("phone")
    @classmethod
    def _valid_indian_mobile(cls, v: str) -> str:
        # blank already rejected by min_length=1; non-normalizable -> 422
        if normalize_indian_mobile(v) is None:
            raise ValueError("phone must be a valid Indian mobile number")
        return v  # store the raw value; normalize on demand

    _check_start = field_validator("start_time")(_validate_half_hour)

    @model_validator(mode="after")
    def _not_both_slot_and_window(self) -> BookingCreate:
        if self.slot_id is not None and (
            self.start_time is not None or self.duration_minutes is not None
        ):
            raise ValueError(
                "Provide either slot_id (slot mode) or start_time + "
                "duration_minutes (open mode), not both."
            )
        return self


class CustomerBookingResult(BaseModel):
    """Response for a created customer booking request."""

    booking_token: str
    advance_paise: int
    payment_instructions: str
    # Online payment (gateway bookings). payment_mode is 'manual' when the branch
    # has no gateway or the gateway was unreachable (gateway_unavailable = True).
    payment_mode: str = "manual"
    payment_session_id: str | None = None
    gateway_mode: str | None = None  # sandbox | production
    online_amount_paise: int | None = None
    hold_expires_at: datetime | None = None
    gateway_unavailable: bool = False
    # Meta ads: the Lead id the browser pixel must use (random, no personal data).
    lead_event_id: str | None = None


class BookingCancelResult(BaseModel):
    """What happened when a customer gave up a held online booking.

    outcome: released | already_released | paid | in_progress | money_recorded |
    not_online. Only the first two free the slot.
    """

    outcome: str


class PaymentCheckout(BaseModel):
    """What the customer page needs to open the gateway checkout."""

    payment_session_id: str
    gateway_mode: str
    amount_paise: int
    expires_at: datetime


class PublicBookingStatus(BaseModel):
    """Read-only booking status looked up by public token."""

    booking_reference: str = ""
    status: str
    booking_name: str
    plan_title: str
    slot_description: str
    booking_date: date
    people: int = 0  # adults (above 10 yrs)
    kids: int = 0  # kids (3-10 yrs)
    total_paise: int
    amount_paid_paise: int
    amount_due_paise: int  # may be negative = overpaid
    is_paid: bool
    # Online payment state. payment_state: none (manual) | awaiting | failed | paid.
    payment_mode: str = "manual"
    payment_state: str = "none"
    advance_paise: int = 0
    hold_expires_at: datetime | None = None
    can_retry: bool = False
    # A payment attempt is under way at the gateway (only known after a refresh).
    payment_in_progress: bool = False


class ContactCreate(BaseModel):
    """Public contact form submission (legacy ``/public/contact``).

    Stored as a ``contact_form`` lead (lead-crm R3.8): email and branch are
    optional; the phone must be a valid Indian mobile (422 otherwise).
    """

    name: str = Field(min_length=1, max_length=120)
    phone: str
    email: str | None = Field(default=None, max_length=254)
    message: str = Field(min_length=1, max_length=2000)
    location_id: int | None = None

    @field_validator("phone")
    @classmethod
    def _check_phone(cls, value: str) -> str:
        normalised = normalize_indian_mobile(value or "")
        if normalised is None:
            raise ValueError("phone must be a valid Indian mobile number")
        return normalised

    @field_validator("name", "message", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("email", mode="before")
    @classmethod
    def _blank_email(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value


class ContactResult(BaseModel):
    """Response for a saved contact lead."""

    message: str


class AdminBookingCreate(BookingCreate):
    """Admin/staff booking creation; adds optional extra charges."""

    discount_paise: int = Field(default=0, ge=0)
    food_paise: int = Field(default=0, ge=0)
    other_paise: int = Field(default=0, ge=0)
    cleaning_paise: int = Field(default=0, ge=0)
    # Open mode only, admin only (enforced in the service): extra minutes past
    # the priced duration, and the flat price for them. Never on the public
    # BookingCreate.
    extra_minutes: int = Field(default=0, ge=0, le=1440)
    extra_time_price_paise: int = Field(default=0, ge=0)
    # Optional advance recorded as the first ledger payment in the SAME
    # transaction as the booking insert. Overpayment is allowed (may exceed the
    # total); when None, no payment is recorded.
    advance_amount_paise: int | None = Field(default=None, gt=0)
    advance_method: Literal["cash", "upi", "card", "other"] | None = None
    # Where the advance was received. Required whenever an advance amount is
    # given; when the method is omitted it defaults to the channel's usual one.
    advance_channel: ManualChannel | None = None
    # Lead CRM: set when the booking is created from a lead (R9.3).
    lead_id: int | None = None

    @model_validator(mode="after")
    def _advance_needs_channel(self) -> AdminBookingCreate:
        if self.advance_amount_paise is None:
            return self
        if self.advance_channel is None:
            raise ValueError("advance_channel is required when an advance is recorded.")
        if self.advance_method is None:
            default_method = CHANNEL_DEFAULT_METHOD[self.advance_channel]
            self.advance_method = default_method  # type: ignore[assignment]
        check_cash_pairing(self.advance_method, self.advance_channel)
        return self


class BookingUpdate(BaseModel):
    """Partial update for an existing booking (all fields optional).

    start_time/duration_minutes may be edited for an OPEN-mode booking (slot_id
    null). For slot-mode bookings the window is fixed by the slot and these are
    ignored by the service.
    """

    people: int | None = Field(default=None, ge=1)  # adults; None = unchanged
    kids: int | None = Field(default=None, ge=0)  # kids (3-10 yrs); None = unchanged
    # Moving the booking to a different plan (same branch). When it differs from
    # the booking's plan the client MUST also send the window for the NEW plan
    # (slot_id in slot mode; start_time + duration_minutes in open mode, whose
    # duration must be offered by the new plan). None / same plan = unchanged.
    plan_id: int | None = None
    # Moving the booking to a different date. When set, the client MUST also send
    # the re-selected window (slot_id for slot mode, or start_time +
    # duration_minutes for open mode) for the new date; the service re-checks
    # availability and rejects a conflict.
    booking_date: date | None = None
    slot_id: int | None = None
    start_time: time | None = None
    duration_minutes: int | None = Field(default=None, gt=0)
    # None = unchanged; 0 = remove the occasion / the cake; otherwise set it.
    occasion_id: int | None = Field(default=None, ge=0)
    cake_id: int | None = Field(default=None, ge=0)
    cake_weight_half_kg: int | None = Field(default=None, ge=1)
    special_decor: list[DecorSelectionIn] | None = None
    combos: list[ComboSelectionIn] | None = None
    led_name: str | None = None
    coupon_code: str | None = None
    discount_paise: int | None = Field(default=None, ge=0)
    food_paise: int | None = Field(default=None, ge=0)
    other_paise: int | None = Field(default=None, ge=0)
    cleaning_paise: int | None = Field(default=None, ge=0)
    # Open mode, admin only (enforced in the service). None = unchanged; 0 clears.
    extra_minutes: int | None = Field(default=None, ge=0, le=1440)
    extra_time_price_paise: int | None = Field(default=None, ge=0)
    booking_name: str | None = None
    phone: str | None = None  # None = unchanged; if present, must be valid Indian mobile
    email: str | None = None  # None = unchanged; email remains optional
    special_person_name: str | None = None
    name_on_cake: str | None = None
    message: str | None = None

    _check_start = field_validator("start_time")(_validate_half_hour)

    @field_validator("phone")
    @classmethod
    def _valid_indian_mobile_if_present(cls, v: str | None) -> str | None:
        if v is None:
            return None  # unchanged
        if not v.strip() or normalize_indian_mobile(v) is None:
            raise ValueError("phone must be a valid Indian mobile number")
        return v


class BookingItemRead(BaseModel):
    """One add-on line item snapshot for a booking."""

    kind: str
    item_id: int | None
    name_snapshot: str
    price_paise: int
    quantity: int
    weight_half_kg: int | None


class BookingRead(BaseModel):
    """Full booking detail with derived amounts and add-on items."""

    id: int
    booking_reference: str
    public_token: str
    location_id: int
    plan_id: int
    slot_id: int | None  # null for open-mode bookings
    # Window snapshot (both modes); open-mode edit pre-fills from these.
    start_time: time | None
    duration_minutes: int | None
    extra_minutes: int = 0
    extra_time_price_paise: int = 0
    booking_date: date
    status: str
    booking_name: str
    email: str | None
    phone: str | None
    special_person_name: str | None
    name_on_cake: str | None
    message: str | None
    people: int  # adults
    kids: int = 0
    occasion_id: int | None
    plan_price_paise: int
    extra_guest_paise: int
    subtotal_paise: int
    discount_paise: int
    food_paise: int
    other_paise: int
    cleaning_paise: int
    led_name: str | None
    coupon_code: str | None
    coupon_discount_paise: int
    total_paise: int
    advance_paise: int
    amount_paid_paise: int
    amount_due_paise: int  # may be negative = overpaid
    is_paid: bool
    # 'manual' (staff confirm the money) or 'gateway' (paid online).
    payment_mode: str = "manual"
    # Money is on this booking but it should not keep it (late or extra online
    # payment). Staff refund it in the gateway dashboard, then void the entry.
    needs_refund: bool = False
    items: list[BookingItemRead]
    payments: list[PaymentRead]
    created_at: datetime


class BookingListItem(BaseModel):
    """Booking row for the admin list view.

    Carries the main columns staff expect from the legacy bookings grid: the
    plan/slot/occasion labels, the special-person name, the discount, the
    special-decor and cake names, and the created-at timestamp — alongside the
    reference, guest count, and the derived payment amounts.
    """

    id: int
    booking_reference: str
    booking_date: date
    status: str
    booking_name: str
    phone: str | None = None
    special_person_name: str | None = None
    people: int  # adults
    kids: int = 0
    plan_title: str
    slot_description: str
    occasion_name: str | None = None
    special_decor: list[str] = []
    cakes: list[str] = []
    combos: list[str] = []
    name_on_cake: str | None = None
    cake_weight_half_kg: int | None = None
    led_name: str | None = None
    map_url: str | None = None
    discount_paise: int
    total_paise: int
    advance_paise: int
    amount_paid_paise: int
    amount_due_paise: int
    is_paid: bool
    created_at: datetime


class BookingListPage(BaseModel):
    """A page of booking list rows plus the total match count for pagination."""

    items: list[BookingListItem]
    total: int
    limit: int
    offset: int


class AcceptBookingRequest(BaseModel):
    """Body for the accept endpoint; admin-only advance override."""

    override_advance: bool = False


class CancelBookingRequest(BaseModel):
    """Body for the cancel endpoint; an optional reason appended to message."""

    reason: str | None = None
