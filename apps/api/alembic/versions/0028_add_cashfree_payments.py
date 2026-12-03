"""add_cashfree_payments

Revision ID: 0028
Revises: 0027

Online payments (Cashfree) support:

- ``bookings.payment_mode`` ('manual' | 'gateway') and ``bookings.hold_expires_at``
  (when a gateway booking's pending slot hold ends). Existing rows are 'manual'.
- ``payment_orders``: one gateway order per payment attempt, remembering the
  payment account that created it.
- ``payment_webhook_events``: handled gateway events, so repeated or concurrent
  deliveries are applied once.
- ``payments.provider_account`` and the unique index ``uq_payments_provider_ref``
  on (provider, provider_account, provider_ref) so one gateway payment can only
  ever create one ledger row.
- two new booking audit event types: 'payment_failed', 'payment_needs_refund'.

No existing amount, status or date changes.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_EVENT_TYPES = (
    "'created','accepted','rejected','edited','payment_recorded',"
    "'payment_voided','expired','cancelled'"
)
_NEW_EVENT_TYPES = _OLD_EVENT_TYPES + ",'payment_failed','payment_needs_refund'"


def upgrade() -> None:
    # --- bookings ---
    op.add_column(
        "bookings",
        sa.Column(
            "payment_mode", sa.String(), nullable=False, server_default=sa.text("'manual'")
        ),
    )
    op.add_column(
        "bookings", sa.Column("hold_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        "ck_bookings_payment_mode", "bookings", "payment_mode IN ('manual','gateway')"
    )

    # --- payments ---
    op.add_column("payments", sa.Column("provider_account", sa.String(), nullable=True))
    op.create_index(
        "uq_payments_provider_ref",
        "payments",
        ["provider", "provider_account", "provider_ref"],
        unique=True,
        postgresql_where=sa.text("provider_ref IS NOT NULL"),
    )

    # --- booking audit events ---
    op.drop_constraint("ck_booking_events_type", "booking_events", type_="check")
    op.create_check_constraint(
        "ck_booking_events_type",
        "booking_events",
        f"event_type IN ({_NEW_EVENT_TYPES})",
    )

    # --- payment_orders ---
    op.create_table(
        "payment_orders",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("booking_id", sa.BigInteger(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("account_key", sa.String(), nullable=False),
        sa.Column("provider_order_id", sa.String(), nullable=False),
        sa.Column("cf_order_id", sa.String(), nullable=True),
        sa.Column("payment_session_id", sa.Text(), nullable=True),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_payment_orders_booking_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("provider_order_id", name="uq_payment_orders_provider_order"),
        sa.UniqueConstraint("booking_id", "attempt", name="uq_payment_orders_booking_attempt"),
        sa.CheckConstraint("amount_paise > 0", name="ck_payment_orders_amount_positive"),
        sa.CheckConstraint(
            "status IN ('active','paid','failed','expired')",
            name="ck_payment_orders_status",
        ),
        sa.CheckConstraint("attempt >= 1", name="ck_payment_orders_attempt_positive"),
    )
    op.create_index("ix_payment_orders_booking_id", "payment_orders", ["booking_id"])

    # --- payment_webhook_events ---
    op.create_table(
        "payment_webhook_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("account_key", sa.String(), nullable=False),
        sa.Column("event_key", sa.String(), nullable=False),
        sa.Column("provider_order_id", sa.String(), nullable=True),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "provider",
            "account_key",
            "event_key",
            name="uq_payment_webhook_events_event",
        ),
    )


def downgrade() -> None:
    op.drop_table("payment_webhook_events")
    op.drop_index("ix_payment_orders_booking_id", table_name="payment_orders")
    op.drop_table("payment_orders")

    # Restore the narrower audit CHECK. Rows that already use a new event type
    # would block it, so they are removed first (they only exist once the gateway
    # has been used).
    op.execute(
        "DELETE FROM booking_events WHERE event_type IN "
        "('payment_failed','payment_needs_refund')"
    )
    op.drop_constraint("ck_booking_events_type", "booking_events", type_="check")
    op.create_check_constraint(
        "ck_booking_events_type",
        "booking_events",
        f"event_type IN ({_OLD_EVENT_TYPES})",
    )

    op.drop_index("uq_payments_provider_ref", table_name="payments")
    op.drop_column("payments", "provider_account")

    op.drop_constraint("ck_bookings_payment_mode", "bookings", type_="check")
    op.drop_column("bookings", "hold_expires_at")
    op.drop_column("bookings", "payment_mode")
