"""Build the exact event sent to Meta's Conversions API (pure: no I/O, no clock).

Only the fields listed in ``PayloadInput`` can reach Meta. There is no field for a
name, message, notes, coupon, cake text, payment method or payment reference, so
they cannot leak in by mistake.

Contact details are normalised and SHA-256 hashed, as Meta requires. The plain
phone number and email are never part of the result. IP address, browser user
agent and the ``_fbp`` / ``_fbc`` cookies are sent as they are (Meta needs them
unhashed). Field rules checked against Meta's "Customer information parameters"
and "Using the API" pages on 4 Dec 2026.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit

from app.core.phone import normalize_indian_mobile

EVENT_LEAD = "Lead"
EVENT_PURCHASE = "Purchase"

_FBP = re.compile(r"^fb\.\d\.\d+\.\d+$")
_FBC = re.compile(r"^fb\.\d\.\d+\..+$")
_FBCLID = re.compile(r"^[A-Za-z0-9_\-]{1,500}$")
_MAX_TEXT = 2000


@dataclass(frozen=True)
class PayloadInput:
    event_name: str  # "Lead" | "Purchase"
    event_id: str
    event_time: datetime  # timezone-aware
    phone: str | None = None
    email: str | None = None
    client_ip: str | None = None
    user_agent: str | None = None
    fbp: str | None = None
    fbc: str | None = None
    fbclid: str | None = None
    # When the fbclid was first seen (for building fbc when no cookie exists).
    fbclid_seen_at: datetime | None = None
    source_url: str | None = None
    value_paise: int | None = None  # Purchase only
    content_name: str | None = None


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_phone(raw: str | None) -> str | None:
    """Digits with country code: the app's 10-digit Indian mobile with 91 in front.

    Uses the app's one phone rule (``core.phone``). Anything that is not a valid
    Indian mobile returns None, so the field is left out rather than sent wrong.
    """
    if not raw:
        return None
    mobile = normalize_indian_mobile(raw)
    return f"91{mobile}" if mobile else None


def normalize_email(raw: str | None) -> str | None:
    """Trimmed and lower case, with exactly one @ and something either side."""
    if not raw:
        return None
    email = raw.strip().lower()
    if email.count("@") != 1 or any(c.isspace() for c in email):
        return None
    local, domain = email.split("@")
    if not local or not domain or "." not in domain:
        return None
    return email


def strip_query(url: str | None) -> str | None:
    """Drop the query string and fragment (they can hold personal data)."""
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return cleaned[:500]


def build_fbc(fbc: str | None, fbclid: str | None, seen_at: datetime | None) -> str | None:
    """The saved ``_fbc`` cookie, else Meta's format built from the click id."""
    if fbc and _FBC.match(fbc):
        return fbc
    if fbclid and _FBCLID.match(fbclid) and seen_at is not None:
        return f"fb.1.{int(seen_at.timestamp() * 1000)}.{fbclid}"
    return None


def rupees(paise: int) -> float:
    """Paise to rupees for Meta's ``value`` (two decimals, exact)."""
    return float(Decimal(paise) / Decimal(100))


def build_event(inp: PayloadInput) -> dict:
    """The event as Meta expects it. Same input, same output."""
    if inp.event_name not in (EVENT_LEAD, EVENT_PURCHASE):
        raise ValueError("Only Lead and Purchase are sent.")
    if inp.event_time.tzinfo is None:
        raise ValueError("event_time must be timezone-aware.")

    user_data: dict[str, object] = {}
    phone = normalize_phone(inp.phone)
    if phone:
        hashed = sha256_hex(phone)
        user_data["ph"] = [hashed]
        user_data["external_id"] = [hashed]
    email = normalize_email(inp.email)
    if email:
        user_data["em"] = [sha256_hex(email)]
    if inp.client_ip:
        user_data["client_ip_address"] = inp.client_ip.strip()[:64]
    if inp.user_agent:
        user_data["client_user_agent"] = inp.user_agent.strip()[:500]
    if inp.fbp and _FBP.match(inp.fbp):
        user_data["fbp"] = inp.fbp
    fbc = build_fbc(inp.fbc, inp.fbclid, inp.fbclid_seen_at)
    if fbc:
        user_data["fbc"] = fbc

    custom_data: dict[str, object] = {}
    if inp.event_name == EVENT_PURCHASE:
        if inp.value_paise is None or inp.value_paise <= 0:
            raise ValueError("A Purchase needs a positive amount.")
        custom_data["value"] = rupees(inp.value_paise)
        custom_data["currency"] = "INR"
    if inp.content_name:
        custom_data["content_name"] = inp.content_name.strip()[:200]
    custom_data["content_type"] = "product"

    event: dict[str, object] = {
        "event_name": inp.event_name,
        "event_time": int(inp.event_time.timestamp()),
        "event_id": inp.event_id,
        "action_source": "website",
        "user_data": user_data,
        "custom_data": custom_data,
    }
    source_url = strip_query(inp.source_url)
    if source_url:
        event["event_source_url"] = source_url
    return event


_TOKEN_PARAM = re.compile(r"(access_token[\"']?\s*[:=]\s*[\"']?)[^\"'&\s,}]+", re.I)
_TOKEN_SHAPE = re.compile(r"EA[A-Za-z0-9]{20,}")
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_LONG_DIGITS = re.compile(r"\d{10,}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def safe_text(raw: str | None, secrets: Sequence[str] = ()) -> str | None:
    """Text from Meta made safe to store or log.

    Removes the token (by value and by shape), ``access_token=...`` parts, email
    addresses and runs of 10 or more digits (phone numbers), strips control
    characters and cuts to 2,000 characters.
    """
    if raw is None:
        return None
    text = str(raw)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    text = _TOKEN_PARAM.sub(r"\1[redacted]", text)
    text = _TOKEN_SHAPE.sub("[redacted]", text)
    text = _EMAIL.sub("[redacted]", text)
    text = _LONG_DIGITS.sub("[redacted]", text)
    text = _CONTROL.sub(" ", text)
    return text[:_MAX_TEXT]
