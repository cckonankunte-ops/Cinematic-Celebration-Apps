"""Meta Conversions API outbox and matching details.

``MetaEvent`` is one server event to send to Meta (the outbox). Business code only
inserts rows, in the same transaction as the booking, enquiry or payment; a cron job
sends them. The unique ``(event_name, event_id)`` constraint is the main guard
against counting anything twice: a repeated webhook, reconcile or restart simply
hits it.

``MetaContext`` keeps the browser and request details Meta uses to match a person
(the ``_fbp`` / ``_fbc`` cookies, IP address, browser), saved with the lead or the
booking. A booking that has one is a website booking; staff bookings never do.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

META_EVENT_NAMES = ("Lead", "Purchase")
META_EVENT_STATUSES = ("pending", "sending", "sent", "failed")


class MetaEvent(Base):
    __tablename__ = "meta_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_name: Mapped[str] = mapped_column(Text, nullable=False)
    event_id: Mapped[str] = mapped_column(Text, nullable=False)
    lead_id: Mapped[int | None] = mapped_column(
        ForeignKey("leads.id", ondelete="SET NULL"), nullable=True
    )
    booking_id: Mapped[int | None] = mapped_column(
        ForeignKey("bookings.id", ondelete="SET NULL"), nullable=True
    )
    # The payment that created a Purchase.
    payment_id: Mapped[int | None] = mapped_column(
        ForeignKey("payments.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    # The exact event sent to Meta: hashed contact details only. Cleared after 90
    # days once sent or failed.
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # When the thing happened (Meta refuses events older than 7 days).
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Safe text only (no token, no contact details), at most 2,000 characters.
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("event_name", "event_id", name="uq_meta_events_name_event_id"),
        CheckConstraint(
            "event_name IN ('Lead','Purchase')", name="ck_meta_events_event_name"
        ),
        CheckConstraint(
            "status IN ('pending','sending','sent','failed')", name="ck_meta_events_status"
        ),
        CheckConstraint("attempt_count >= 0", name="ck_meta_events_attempts_nonneg"),
        CheckConstraint(
            "last_error IS NULL OR char_length(last_error) <= 2000",
            name="ck_meta_events_last_error_len",
        ),
        Index("ix_meta_events_status_next", "status", "next_attempt_at"),
        Index("ix_meta_events_booking_id", "booking_id"),
    )


class MetaContext(Base):
    __tablename__ = "meta_contexts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    lead_id: Mapped[int | None] = mapped_column(
        ForeignKey("leads.id", ondelete="CASCADE"), nullable=True
    )
    booking_id: Mapped[int | None] = mapped_column(
        ForeignKey("bookings.id", ondelete="CASCADE"), nullable=True
    )
    fbp: Mapped[str | None] = mapped_column(Text, nullable=True)
    fbc: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Cleared 30 days after capture.
    client_ip: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Page address without its query string or fragment.
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("lead_id", name="uq_meta_contexts_lead_id"),
        UniqueConstraint("booking_id", name="uq_meta_contexts_booking_id"),
        CheckConstraint(
            "(lead_id IS NULL) <> (booking_id IS NULL)",
            name="ck_meta_contexts_one_owner",
        ),
        CheckConstraint(
            "fbp IS NULL OR (char_length(fbp) <= 200 AND fbp ~ '^fb\\.[0-9]\\.[0-9]+\\.[0-9]+$')",
            name="ck_meta_contexts_fbp",
        ),
        CheckConstraint(
            "fbc IS NULL OR (char_length(fbc) <= 700 AND fbc ~ '^fb\\.[0-9]\\.[0-9]+\\..+$')",
            name="ck_meta_contexts_fbc",
        ),
        CheckConstraint(
            "user_agent IS NULL OR char_length(user_agent) <= 500",
            name="ck_meta_contexts_user_agent_len",
        ),
        CheckConstraint(
            "source_url IS NULL OR char_length(source_url) <= 500",
            name="ck_meta_contexts_source_url_len",
        ),
        CheckConstraint(
            "client_ip IS NULL OR char_length(client_ip) <= 64",
            name="ck_meta_contexts_client_ip_len",
        ),
    )
