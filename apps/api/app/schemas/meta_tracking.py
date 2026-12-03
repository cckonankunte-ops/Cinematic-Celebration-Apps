"""Meta ads tracking schemas (part 1: browser pixel)."""

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class MetaSettingsRead(BaseModel):
    """What the admin screen shows. Nothing here is secret."""

    enabled: bool
    pixel_id: str | None
    updated_at: datetime | None


class MetaSettingsUpdate(BaseModel):
    """Partial update: omit a field to leave it as it is."""

    enabled: bool | None = None
    # Digits only. An empty string clears the Pixel ID.
    pixel_id: str | None = Field(default=None, max_length=32)

    @field_validator("pixel_id")
    @classmethod
    def _digits_only(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if cleaned and not cleaned.isascii():
            raise ValueError("The Pixel ID must contain digits only.")
        if cleaned and not cleaned.isdigit():
            raise ValueError("The Pixel ID must contain digits only.")
        return cleaned


class MetaPublicConfig(BaseModel):
    """The only tracking facts the public site is told."""

    enabled: bool
    pixel_id: str | None
