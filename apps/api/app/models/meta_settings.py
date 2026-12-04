"""Meta (Facebook / Instagram) ads tracking settings.

One row only (``id = 1``). Part 1 of the feature stores just what the browser pixel
needs: whether tracking is on and the public Pixel ID. Nothing here is secret. The
Conversions API access token is not stored yet (it needs encryption and is added
with the server-side events).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class MetaSettings(Base):
    __tablename__ = "meta_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # The public Pixel ID (digits only). Safe to expose to browsers.
    pixel_id: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    updated_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        CheckConstraint("id = 1", name="ck_meta_settings_single_row"),
        CheckConstraint(
            "pixel_id IS NULL OR pixel_id ~ '^[0-9]{1,32}$'",
            name="ck_meta_settings_pixel_id_digits",
        ),
    )
