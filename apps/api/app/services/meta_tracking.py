"""Meta ads tracking settings (part 1: browser pixel).

Business rules:

* No settings row means tracking is off.
* Tracking can only be switched on while a Pixel ID is saved.
* The public config tells the site to load the pixel only when it is on and has a
  Pixel ID. It never returns anything else.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.errors import ValidationFailedError
from app.models.meta_settings import MetaSettings
from app.schemas.meta_tracking import MetaPublicConfig, MetaSettingsRead, MetaSettingsUpdate

SETTINGS_ID = 1


def _row(db: Session) -> MetaSettings | None:
    return db.get(MetaSettings, SETTINGS_ID)


def to_read(row: MetaSettings | None) -> MetaSettingsRead:
    if row is None:
        return MetaSettingsRead(enabled=False, pixel_id=None, updated_at=None)
    return MetaSettingsRead(
        enabled=row.enabled, pixel_id=row.pixel_id, updated_at=row.updated_at
    )


def get_settings(db: Session) -> MetaSettingsRead:
    return to_read(_row(db))


def update_settings(db: Session, body: MetaSettingsUpdate, *, user_id: int) -> MetaSettingsRead:
    """Apply a partial update and commit. Rejects 'on' without a Pixel ID."""
    row = _row(db)
    enabled = row.enabled if row is not None else False
    pixel_id = row.pixel_id if row is not None else None

    if body.enabled is not None:
        enabled = body.enabled
    if body.pixel_id is not None:
        pixel_id = body.pixel_id or None  # empty string clears it

    if enabled and not pixel_id:
        raise ValidationFailedError("Add the Pixel ID before turning tracking on.")

    if row is None:
        row = MetaSettings(id=SETTINGS_ID)
        db.add(row)
    row.enabled = enabled
    row.pixel_id = pixel_id
    row.updated_by_user_id = user_id
    db.commit()
    db.refresh(row)
    return to_read(row)


def public_config(db: Session) -> MetaPublicConfig:
    """What the customer site may know: on or off, and the public Pixel ID."""
    row = _row(db)
    if row is None or not row.enabled or not row.pixel_id:
        return MetaPublicConfig(enabled=False, pixel_id=None)
    return MetaPublicConfig(enabled=True, pixel_id=row.pixel_id)
