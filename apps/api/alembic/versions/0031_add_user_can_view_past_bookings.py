"""add_user_can_view_past_bookings

Revision ID: 0031
Revises: 0030

Staff and receptionists see only today's and upcoming bookings unless an admin
allows past ones for that user. The column is NOT NULL and defaults to false, so
every existing user starts without past-booking access (admins ignore the flag).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "can_view_past_bookings",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "can_view_past_bookings")
