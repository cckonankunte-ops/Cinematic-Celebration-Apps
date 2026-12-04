"""add_meta_server_events

Revision ID: 0030
Revises: 0029

Meta ads tracking, part 2 (server events through the Conversions API):

- ``meta_settings.server_enabled`` and ``meta_settings.test_event_code``. The access
  token is NOT stored: it lives only in the server environment.
- ``leads.meta_lead_event_id``: each lead's one Lead event id (unique).
- ``meta_contexts``: the browser and request details used to match a person, kept
  with the lead or the booking (one per lead, one per booking).
- ``meta_events``: the outbox. ``uq_meta_events_name_event_id`` on
  (event_name, event_id) is what stops any event being counted twice.

Additive only: no existing value changes, and the old code runs on this schema.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- meta_settings ---
    op.add_column(
        "meta_settings",
        sa.Column(
            "server_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
    )
    op.add_column("meta_settings", sa.Column("test_event_code", sa.String(), nullable=True))
    op.create_check_constraint(
        "ck_meta_settings_test_event_code",
        "meta_settings",
        "test_event_code IS NULL OR test_event_code ~ '^[A-Za-z0-9_-]{1,64}$'",
    )

    # --- leads ---
    op.add_column("leads", sa.Column("meta_lead_event_id", sa.Text(), nullable=True))
    op.create_index(
        "uq_leads_meta_lead_event_id", "leads", ["meta_lead_event_id"], unique=True
    )

    # --- meta_contexts ---
    op.create_table(
        "meta_contexts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("lead_id", sa.BigInteger(), nullable=True),
        sa.Column("booking_id", sa.BigInteger(), nullable=True),
        sa.Column("fbp", sa.Text(), nullable=True),
        sa.Column("fbc", sa.Text(), nullable=True),
        sa.Column("client_ip", sa.Text(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["lead_id"], ["leads.id"], name="fk_meta_contexts_lead_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_meta_contexts_booking_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("lead_id", name="uq_meta_contexts_lead_id"),
        sa.UniqueConstraint("booking_id", name="uq_meta_contexts_booking_id"),
        sa.CheckConstraint(
            "(lead_id IS NULL) <> (booking_id IS NULL)", name="ck_meta_contexts_one_owner"
        ),
        sa.CheckConstraint(
            r"fbp IS NULL OR (char_length(fbp) <= 200 AND fbp ~ '^fb\.[0-9]\.[0-9]+\.[0-9]+$')",
            name="ck_meta_contexts_fbp",
        ),
        sa.CheckConstraint(
            r"fbc IS NULL OR (char_length(fbc) <= 700 AND fbc ~ '^fb\.[0-9]\.[0-9]+\..+$')",
            name="ck_meta_contexts_fbc",
        ),
        sa.CheckConstraint(
            "user_agent IS NULL OR char_length(user_agent) <= 500",
            name="ck_meta_contexts_user_agent_len",
        ),
        sa.CheckConstraint(
            "source_url IS NULL OR char_length(source_url) <= 500",
            name="ck_meta_contexts_source_url_len",
        ),
        sa.CheckConstraint(
            "client_ip IS NULL OR char_length(client_ip) <= 64",
            name="ck_meta_contexts_client_ip_len",
        ),
    )

    # --- meta_events (outbox) ---
    op.create_table(
        "meta_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("event_name", sa.Text(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("lead_id", sa.BigInteger(), nullable=True),
        sa.Column("booking_id", sa.BigInteger(), nullable=True),
        sa.Column("payment_id", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("payload", postgresql.JSONB(), nullable=True),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_http_status", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["lead_id"], ["leads.id"], name="fk_meta_events_lead_id", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name="fk_meta_events_booking_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["payment_id"],
            ["payments.id"],
            name="fk_meta_events_payment_id",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("event_name", "event_id", name="uq_meta_events_name_event_id"),
        sa.CheckConstraint(
            "event_name IN ('Lead','Purchase')", name="ck_meta_events_event_name"
        ),
        sa.CheckConstraint(
            "status IN ('pending','sending','sent','failed')", name="ck_meta_events_status"
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_meta_events_attempts_nonneg"),
        sa.CheckConstraint(
            "last_error IS NULL OR char_length(last_error) <= 2000",
            name="ck_meta_events_last_error_len",
        ),
    )
    op.create_index(
        "ix_meta_events_status_next", "meta_events", ["status", "next_attempt_at"]
    )
    op.create_index("ix_meta_events_booking_id", "meta_events", ["booking_id"])


def downgrade() -> None:
    op.drop_index("ix_meta_events_booking_id", table_name="meta_events")
    op.drop_index("ix_meta_events_status_next", table_name="meta_events")
    op.drop_table("meta_events")
    op.drop_table("meta_contexts")
    op.drop_index("uq_leads_meta_lead_event_id", table_name="leads")
    op.drop_column("leads", "meta_lead_event_id")
    op.drop_constraint("ck_meta_settings_test_event_code", "meta_settings", type_="check")
    op.drop_column("meta_settings", "test_event_code")
    op.drop_column("meta_settings", "server_enabled")
