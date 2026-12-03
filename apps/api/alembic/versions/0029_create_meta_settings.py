"""create_meta_settings

Revision ID: 0029
Revises: 0028

Meta ads tracking, part 1 (browser pixel): a single-row ``meta_settings`` table
holding the on/off switch and the public Pixel ID. No secrets are stored here. The
table starts empty, which the API treats as "tracking off".
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "meta_settings",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("pixel_id", sa.String(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_by_user_id", sa.Integer(), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_meta_settings_single_row"),
        sa.CheckConstraint(
            "pixel_id IS NULL OR pixel_id ~ '^[0-9]{1,32}$'",
            name="ck_meta_settings_pixel_id_digits",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_user_id"],
            ["users.id"],
            name="fk_meta_settings_updated_by_user_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_meta_settings"),
    )


def downgrade() -> None:
    op.drop_table("meta_settings")
