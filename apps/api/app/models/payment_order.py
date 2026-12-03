"""Online payment attempts and processed gateway events.

``PaymentOrder`` is one gateway order for a booking (a booking can have several,
one per retry). It remembers the payment ACCOUNT that created it, so webhooks,
reconciliation and the expiry job always use that account even if the
branch-to-account mapping changes afterwards.

``PaymentWebhookEvent`` records every gateway event already handled, so a repeated
or concurrent delivery is applied once. It stores no payload (the body contains
customer details).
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
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

PAYMENT_ORDER_STATUSES = ("active", "paid", "failed", "expired")


class PaymentOrder(Base):
    __tablename__ = "payment_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(
        ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String, nullable=False)
    # The payment account that created the order (a key from payment_config).
    account_key: Mapped[str] = mapped_column(String, nullable=False)
    # Our order id: "<booking_reference>-<attempt>"; unique across all orders.
    provider_order_id: Mapped[str] = mapped_column(String, nullable=False)
    cf_order_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Lets us reopen checkout for the same attempt without creating a new order.
    payment_session_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="active")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        UniqueConstraint("provider_order_id", name="uq_payment_orders_provider_order"),
        UniqueConstraint("booking_id", "attempt", name="uq_payment_orders_booking_attempt"),
        CheckConstraint("amount_paise > 0", name="ck_payment_orders_amount_positive"),
        CheckConstraint(
            "status IN ('active','paid','failed','expired')",
            name="ck_payment_orders_status",
        ),
        CheckConstraint("attempt >= 1", name="ck_payment_orders_attempt_positive"),
        Index("ix_payment_orders_booking_id", "booking_id"),
    )


class PaymentWebhookEvent(Base):
    __tablename__ = "payment_webhook_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    account_key: Mapped[str] = mapped_column(String, nullable=False)
    # "<event type>:<cf_payment_id>:<payment_status>" (no idempotency header in
    # the pinned webhook version).
    event_key: Mapped[str] = mapped_column(String, nullable=False)
    provider_order_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # applied | duplicate | ignored | late_refund_needed | ...
    outcome: Mapped[str] = mapped_column(String, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "account_key",
            "event_key",
            name="uq_payment_webhook_events_event",
        ),
    )
