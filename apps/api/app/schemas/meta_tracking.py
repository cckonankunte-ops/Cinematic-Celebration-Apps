"""Meta ads tracking schemas (browser pixel and server events)."""

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

_FBP = r"^fb\.\d\.\d+\.\d+$"
_FBC = r"^fb\.\d\.\d+\..+$"


class MetaIn(BaseModel):
    """Browser details sent with a lead, enquiry or booking (all optional).

    Used only to match the person on Meta's side. A value that does not look right
    is dropped rather than failing the request.
    """

    model_config = ConfigDict(extra="ignore")

    fbp: str | None = Field(default=None, max_length=200, pattern=_FBP)
    fbc: str | None = Field(default=None, max_length=700, pattern=_FBC)
    source_url: str | None = Field(default=None, max_length=2000)


def lenient_meta(value: Any, handler: Any) -> MetaIn | None:
    """Wrap validator body: a bad ``meta`` becomes None instead of a 422."""
    try:
        return handler(value)
    except ValidationError:
        return None


class MetaSettingsRead(BaseModel):
    """What the admin screen shows. Nothing here is secret (never the token)."""

    enabled: bool
    pixel_id: str | None
    server_enabled: bool = False
    test_event_code: str | None = None
    # Only whether the server has META_CAPI_ACCESS_TOKEN set; never the value.
    token_configured: bool = False
    updated_at: datetime | None


class MetaSettingsUpdate(BaseModel):
    """Partial update: omit a field to leave it as it is. No token field, ever."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    # Digits only. An empty string clears the Pixel ID.
    pixel_id: str | None = Field(default=None, max_length=32)
    server_enabled: bool | None = None
    # From Events Manager > Test events. An empty string clears it.
    test_event_code: str | None = Field(default=None, max_length=64)

    @field_validator("test_event_code")
    @classmethod
    def _code_shape(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if cleaned and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", cleaned):
            raise ValueError("The Test Event Code may use only letters, digits, - and _.")
        return cleaned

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


class MetaConnectionResult(BaseModel):
    """Test connection outcome; ``message`` is safe text (no token)."""

    ok: bool
    message: str


class MetaEventSummary(BaseModel):
    """Server events in the last 7 days, so the admin can see it working."""

    sent: int
    waiting: int
    failed: int
    last_sent_at: datetime | None
    last_failed_at: datetime | None
