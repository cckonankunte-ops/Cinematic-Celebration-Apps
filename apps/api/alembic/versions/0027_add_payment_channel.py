"""add_payment_channel

Revision ID: 0027
Revises: 0026

Adds ``payments.channel``: where a payment was received (cash, shop QR, POS
machine, advance QR, Cashfree online, other). It is NULL for older payments.

Data-only backfill (no amounts, dates or booking links change):
- cash payments get channel ``cash``;
- reversal rows copy their original's channel.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHANNELS = "('cash','shop_qr','pos','advance_qr','cashfree','other')"

# Originals first, then reversals copy their original's channel. Kept as module
# constants so a test can run exactly what the migration runs.
BACKFILL_STATEMENTS = (
    "UPDATE payments SET channel = 'cash' "
    "WHERE method = 'cash' AND reverses_payment_id IS NULL",
    "UPDATE payments AS r SET channel = o.channel "
    "FROM payments AS o "
    "WHERE r.reverses_payment_id = o.id AND r.channel IS NULL",
)


def upgrade() -> None:
    op.add_column("payments", sa.Column("channel", sa.String(), nullable=True))
    op.create_check_constraint(
        "ck_payments_channel",
        "payments",
        f"channel IS NULL OR channel IN {CHANNELS}",
    )
    # Cash method and cash channel always go together; any other pairing is fine.
    op.create_check_constraint(
        "ck_payments_cash_consistent",
        "payments",
        "(method <> 'cash' OR channel IS NULL OR channel = 'cash') "
        "AND (channel IS DISTINCT FROM 'cash' OR method = 'cash')",
    )
    op.create_index("ix_payments_received_at", "payments", ["received_at"])

    for statement in BACKFILL_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    op.drop_index("ix_payments_received_at", table_name="payments")
    op.drop_constraint("ck_payments_cash_consistent", "payments", type_="check")
    op.drop_constraint("ck_payments_channel", "payments", type_="check")
    op.drop_column("payments", "channel")
