"""Meta Conversions API payload and safe text (pure functions).

Checks the privacy rules: contact details only ever leave as SHA-256 hashes of the
normalised value, only the allowed fields are sent, the value is the payment
amount, and text from Meta never keeps the token or contact details.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.services.meta_payload import (
    PayloadInput,
    build_event,
    build_fbc,
    normalize_email,
    normalize_phone,
    rupees,
    safe_text,
    strip_query,
)

T = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
PHONE = "9876543210"
EMAIL = "Priya.S@Example.com"


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def lead(**over) -> PayloadInput:
    values = {"event_name": "Lead", "event_id": "lead-abc", "event_time": T}
    values.update(over)
    return PayloadInput(**values)


def purchase(**over) -> PayloadInput:
    values = {
        "event_name": "Purchase",
        "event_id": "purchase-tok",
        "event_time": T,
        "value_paise": 50000,
        "content_name": "Show",
    }
    values.update(over)
    return PayloadInput(**values)


# --- phone and email ----------------------------------------------------------------
@pytest.mark.parametrize(
    "raw", ["9876543210", "+91 98765 43210", "919876543210", "09876543210", "98765-43210"]
)
def test_a_phone_becomes_91_and_ten_digits(raw: str) -> None:
    assert normalize_phone(raw) == "919876543210"


@pytest.mark.parametrize("raw", [None, "", "12345", "1234567890", "abcdefghij"])
def test_an_invalid_phone_is_left_out(raw) -> None:
    assert normalize_phone(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("  Priya.S@Example.com ", "priya.s@example.com"), ("a@b.in", "a@b.in")],
)
def test_an_email_is_trimmed_and_lower_cased(raw: str, expected: str) -> None:
    assert normalize_email(raw) == expected


@pytest.mark.parametrize(
    "raw", [None, "", "no-at-sign", "a@@b.in", "@b.in", "a@", "a b@c.in", "a@b"]
)
def test_an_invalid_email_is_left_out(raw) -> None:
    assert normalize_email(raw) is None


def test_contact_details_are_sent_only_as_hashes() -> None:
    event = build_event(lead(phone=PHONE, email=EMAIL))

    assert event["user_data"]["ph"] == [sha("919876543210")]
    assert event["user_data"]["external_id"] == [sha("919876543210")]
    assert event["user_data"]["em"] == [sha("priya.s@example.com")]
    text = json.dumps(event)
    assert PHONE not in text and "priya" not in text.lower() and "@" not in text


@given(st.text(max_size=40), st.text(max_size=60))
def test_no_raw_contact_detail_ever_appears(phone: str, email: str) -> None:
    event = build_event(lead(phone=phone, email=email))
    user = event["user_data"]
    for key in ("ph", "em", "external_id"):
        for value in user.get(key, []):
            assert len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    normalised = normalize_phone(phone)
    if normalised:
        assert normalised not in json.dumps(event)
    else:
        assert "ph" not in user


def test_empty_details_are_left_out() -> None:
    event = build_event(lead())
    assert event["user_data"] == {}


# --- event shape -------------------------------------------------------------------------
def test_a_lead_has_the_basics_and_no_value() -> None:
    event = build_event(lead(content_name="Show", source_url="https://site.in/book?phone=9"))

    assert event["event_name"] == "Lead"
    assert event["event_id"] == "lead-abc"
    assert event["event_time"] == int(T.timestamp())
    assert event["action_source"] == "website"
    assert event["event_source_url"] == "https://site.in/book"
    assert event["custom_data"] == {"content_name": "Show", "content_type": "product"}


def test_a_purchase_carries_the_amount_paid_in_rupees() -> None:
    event = build_event(purchase(value_paise=149950))
    assert event["custom_data"]["value"] == 1499.5
    assert event["custom_data"]["currency"] == "INR"


@pytest.mark.parametrize("paise", [None, 0, -100])
def test_a_purchase_needs_a_positive_amount(paise) -> None:
    with pytest.raises(ValueError):
        build_event(purchase(value_paise=paise))


def test_only_lead_and_purchase_can_be_built() -> None:
    with pytest.raises(ValueError):
        build_event(lead(event_name="BookingConfirmed"))


def test_event_time_must_carry_a_timezone() -> None:
    with pytest.raises(ValueError):
        build_event(lead(event_time=datetime(2026, 12, 4, 10, 0)))


def test_only_allowed_fields_are_sent() -> None:
    event = build_event(
        purchase(
            phone=PHONE,
            email=EMAIL,
            client_ip="1.2.3.4",
            user_agent="Mozilla/5.0",
            fbp="fb.1.1558571054389.1098115397",
            fbc="fb.1.1554763741205.AbC",
            source_url="https://site.in/booking-status",
        )
    )
    assert set(event) == {
        "event_name",
        "event_time",
        "event_id",
        "action_source",
        "user_data",
        "custom_data",
        "event_source_url",
    }
    assert set(event["user_data"]) <= {
        "ph",
        "em",
        "external_id",
        "client_ip_address",
        "client_user_agent",
        "fbp",
        "fbc",
    }
    assert set(event["custom_data"]) <= {"value", "currency", "content_name", "content_type"}


def test_the_same_input_always_gives_the_same_event() -> None:
    inp = purchase(phone=PHONE, email=EMAIL, client_ip="1.2.3.4")
    assert build_event(inp) == build_event(inp)


def test_event_time_is_the_same_moment_in_any_timezone() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    assert build_event(lead(event_time=T.astimezone(ist)))["event_time"] == int(T.timestamp())


# --- cookies and urls ----------------------------------------------------------------------
def test_a_bad_fbp_cookie_is_left_out() -> None:
    assert "fbp" not in build_event(lead(fbp="not-a-cookie"))["user_data"]


def test_fbc_prefers_the_cookie() -> None:
    assert build_fbc("fb.1.1.abc", "IwAR9", T) == "fb.1.1.abc"


def test_fbc_is_built_from_the_click_id_when_there_is_no_cookie() -> None:
    assert build_fbc(None, "IwAR9", T) == f"fb.1.{int(T.timestamp() * 1000)}.IwAR9"


@pytest.mark.parametrize(("fbclid", "seen"), [(None, T), ("IwAR9", None), ("bad id!", T)])
def test_fbc_is_left_out_without_a_usable_click(fbclid, seen) -> None:
    assert build_fbc(None, fbclid, seen) is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://site.in/book?utm_source=x#top", "https://site.in/book"),
        ("http://site.in/", "http://site.in/"),
        ("javascript:alert(1)", None),
        ("not a url", None),
        (None, None),
    ],
)
def test_page_addresses_lose_their_query(url, expected) -> None:
    assert strip_query(url) == expected


def test_rupees_are_exact() -> None:
    assert rupees(1) == 0.01 and rupees(50000) == 500.0


# --- safe text ------------------------------------------------------------------------------
TOKEN = "EAAGm0PX4ZCpsBAKexampletokenvalue1234567890"


def test_the_token_is_removed_however_it_appears() -> None:
    raw = (
        f'{{"error": "bad", "access_token": "{TOKEN}"}} '
        f"url ...?access_token={TOKEN}&x=1 and plain {TOKEN}"
    )
    cleaned = safe_text(raw, secrets=[TOKEN])
    assert TOKEN not in cleaned
    assert "EAAG" not in cleaned


def test_a_token_of_any_shape_is_removed_when_passed() -> None:
    assert "my-secret" not in safe_text("echo my-secret here", secrets=["my-secret"])


def test_contact_details_are_removed() -> None:
    cleaned = safe_text("user priya@example.com phone 919876543210 failed")
    assert "priya@example.com" not in cleaned and "9876543210" not in cleaned


def test_safe_text_is_cut_to_2000_characters() -> None:
    assert len(safe_text("x" * 5000)) == 2000


def test_safe_text_strips_control_characters() -> None:
    assert "\x00" not in safe_text("a\x00b")


def test_safe_text_keeps_nothing_for_nothing() -> None:
    assert safe_text(None) is None
