"""Meta (Facebook / Instagram) ads tracking settings.

One row only (``id = 1``). Holds whether tracking is on, the public Pixel ID (also
the Conversions API dataset ID), whether server events are on, and an optional
Test Event Code. Nothing here is secret: the Conversions API access token lives
only in the server environment (``META_CAPI_ACCESS_TOKEN``).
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
    # Server events (Conversions API) switch.
    server_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # From Events Manager > Test events; for checking the setup only (events sent
    # with it still count, so clear it after testing).
    test_event_code: Mapped[str | None] = mapped_column(String, nullable=True)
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
        CheckConstraint(
            "test_event_code IS NULL OR test_event_code ~ '^[A-Za-z0-9_-]{1,64}$'",
            name="ck_meta_settings_test_event_code",
        ),
    )
