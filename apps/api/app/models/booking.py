"""Booking model and the double-booking partial unique index.

A slot is a shared time window, not a physical room; a plan is the separate themed
room. Uniqueness is therefore per (location, plan, slot, date): only one active
(pending|accepted) booking may exist for a given location + plan + slot + date, and
different plans may share the same slot and date. This is enforced by the partial
unique index ``uq_bookings_active_slot`` declared below.

No payment columns live here (payments are a ledger). No add-on columns live here
(add-ons are booking_items rows). No coupon_code. Amount due / paid are derived.
"""

from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models._mixins import TimestampMixin

BOOKING_STATUS_VALUES = ("pending", "accepted", "rejected", "expired", "cancelled")

booking_status_enum = SAEnum(
    *BOOKING_STATUS_VALUES, name="booking_status", create_constraint=True
)


class Booking(Base, TimestampMixin):
    __tablename__ = "bookings"

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_reference: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    public_token: Mapped[str] = mapped_column(String, nullable=False, unique=True)

    location_id: Mapped[int] = mapped_column(
        ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("plans.id", ondelete="RESTRICT"), nullable=False
    )
    # Nullable: in 'open' booking mode a booking carries its time window
    # (start_time + duration_minutes) directly with no slot row. In 'slot' mode
    # this references the chosen Slot. The occupied-window overlap constraint
    # keys on (location, plan, date, window), NOT slot_id, so both modes are
    # enforced identically.
    slot_id: Mapped[int | None] = mapped_column(
        ForeignKey("slots.id", ondelete="RESTRICT"), nullable=True
    )
    booking_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    # Snapshot of the slot's time at booking creation so later slot edits don't
    # shift historical bookings. Nullable during the retrofit; becomes NOT NULL
    # after backfill. The occupied window used for overlap is
    # [booking_date+start_time, +duration_minutes+CLEANING_BUFFER_MINUTES).
    start_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    duration_minutes: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    # Admin-only extra time on an OPEN-mode booking: minutes added after the
    # priced duration (it holds the calendar) and a flat charge for them. The
    # DB's occupied_range covers duration_minutes + extra_minutes.
    extra_minutes: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )
    extra_time_price_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )

    # customer info
    booking_name: Mapped[str] = mapped_column(String, nullable=False)
    # Email is optional (phone-required is enforced at the schema/service layer);
    # phone stays nullable at the DB level for legacy rows.
    email: Mapped[str | None] = mapped_column(String, nullable=True)
    phone: Mapped[str | None] = mapped_column(String, nullable=True)
    special_person_name: Mapped[str | None] = mapped_column(String, nullable=True)
    name_on_cake: Mapped[str | None] = mapped_column(String, nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # LED text ordered on the booking (e.g. "ARUNA"); may be empty/absent.
    led_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Guest split: ``people`` is the ADULT count (above 10 yrs); ``kids`` (3-10
    # yrs) is additive and defaults to 0. Total guests = people + kids. Keeping
    # ``people`` as adults preserves every existing reader and the extra-guest
    # snapshot; kids pricing is a separate charge computed in pricing.py.
    people: Mapped[int] = mapped_column(Integer, nullable=False)
    kids: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("0")
    )
    occasion_id: Mapped[int | None] = mapped_column(
        ForeignKey("occasions.id", ondelete="SET NULL"), nullable=True
    )

    # money (paise, server-computed; add-on lines live in booking_items)
    plan_price_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    extra_guest_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    subtotal_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    discount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    food_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    other_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cleaning_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    advance_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # Applied-coupon snapshot. coupon_discount_paise is independent of
    # discount_paise (the admin manual discount); both reduce the total.
    coupon_code: Mapped[str | None] = mapped_column(String, nullable=True)
    coupon_discount_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )

    # status + lifecycle
    status: Mapped[str] = mapped_column(
        booking_status_enum, nullable=False, default="pending", index=True
    )
    confirmation_sent_at: Mapped[date | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # How a customer booking is paid: 'manual' (UPI instructions, staff accept it
    # after checking the money) or 'gateway' (paid online; accepted automatically
    # on a confirmed payment). Admin-created bookings are 'manual'.
    payment_mode: Mapped[str] = mapped_column(
        String, nullable=False, default="manual", server_default=text("'manual'")
    )
    # Gateway bookings only: when the pending slot hold ends (the manual hold is
    # created_at + PENDING_HOLD_MINUTES instead).
    hold_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    crm_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        # Double-booking prevention: one active booking per (location, plan, slot, date).
        Index(
            "uq_bookings_active_slot",
            "location_id",
            "plan_id",
            "slot_id",
            "booking_date",
            unique=True,
            postgresql_where=text("status IN ('pending', 'accepted')"),
        ),
        Index("ix_bookings_created_at", "created_at"),
        CheckConstraint("kids >= 0", name="ck_bookings_kids_nonneg"),
        CheckConstraint(
            "payment_mode IN ('manual','gateway')", name="ck_bookings_payment_mode"
        ),
        CheckConstraint("extra_minutes >= 0", name="ck_bookings_extra_minutes_nonneg"),
        CheckConstraint(
            "extra_time_price_paise >= 0", name="ck_bookings_extra_time_price_nonneg"
        ),
    )
