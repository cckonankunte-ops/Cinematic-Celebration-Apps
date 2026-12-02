"""Payment history report (real PostgreSQL).

Rules under test (spec payment-history R3):
- admin only; every individual payment is one row, oldest first;
- the date range uses IST day bounds; only the selected branch is included;
- the channel filter works, including "unspecified" (older payments);
- reversals are their own negative rows and the voided original is flagged;
- the summary covers the whole filtered range even when the page is truncated;
- the export matches the list, is capped, and no customer contact data is sent.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy.orm import Session

from app.models.payment import Payment
from app.services import analytics as analytics_service
from tests.factories import (
    make_booking,
    make_location,
    make_plan,
    make_slot,
    make_user,
)

pytestmark = pytest.mark.integration

_ORIGIN = {"Origin": "http://localhost:5173"}
DAY = date(2099, 11, 21)


def _login(client: TestClient, username: str) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "pw-123456"},
        headers=_ORIGIN,
    )
    assert resp.status_code == 200


def _utc(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2099, 11, day, hour, minute, second, tzinfo=UTC)


def _branch(db: Session, name: str):
    loc = make_location(db, name=name)
    plan = make_plan(db, loc.id)
    slot = make_slot(db, plan.id)
    booking = make_booking(
        db, location_id=loc.id, plan_id=plan.id, slot_id=slot.id, booking_date=DAY,
        status="accepted",
    )
    return loc, booking


def _pay(
    db: Session,
    booking_id: int,
    *,
    amount: int,
    at: datetime,
    method: str = "upi",
    channel: str | None = "shop_qr",
    user_id: int | None = None,
    provider: str | None = None,
    note: str | None = None,
    reverses: int | None = None,
) -> Payment:
    payment = Payment(
        booking_id=booking_id,
        method=method,
        channel=channel,
        amount_paise=amount,
        received_at=at,
        recorded_by_user_id=user_id,
        provider=provider,
        note=note,
        reverses_payment_id=reverses,
    )
    db.add(payment)
    db.flush()
    return payment


def _url(loc_id: int, extra: str = "", day: str = "2099-11-21", to: str | None = None) -> str:
    end = f"&date_to={to}" if to else ""
    return (
        f"/api/v1/admin/analytics/payment-history?location_id={loc_id}"
        f"&date_from={day}{end}{extra}"
    )


@pytest.fixture
def admin(db: Session):
    return make_user(db, "admin", password="pw-123456", location_id=None)


# --- Access (T7) -------------------------------------------------------------
def test_only_admins_can_read_the_history(client: TestClient, db: Session) -> None:
    loc, _booking = _branch(db, "Hulimavu")
    receptionist = make_user(db, "receptionist", password="pw-123456", location_id=loc.id)
    staff = make_user(db, "staff", password="pw-123456", location_id=loc.id)
    db.commit()

    assert client.get(_url(loc.id)).status_code == 401

    for user in (receptionist, staff):
        _login(client, user.username)
        assert client.get(_url(loc.id)).status_code == 403
        export = client.get(_url(loc.id).replace("payment-history", "payment-history/export"))
        assert export.status_code == 403


# --- Date range in IST (T8) ---------------------------------------------------
def test_range_uses_ist_day_bounds(client: TestClient, db: Session, admin) -> None:
    loc, booking = _branch(db, "Hulimavu")
    # 21 Nov in IST runs from 20 Nov 18:30 UTC to 21 Nov 18:30 UTC.
    before = _pay(db, booking.id, amount=1, at=_utc(20, 18, 29, 59))
    first = _pay(db, booking.id, amount=2, at=_utc(20, 18, 30))
    last = _pay(db, booking.id, amount=3, at=_utc(21, 18, 29, 59))
    after = _pay(db, booking.id, amount=4, at=_utc(21, 18, 30))
    db.commit()
    _login(client, admin.username)

    body = client.get(_url(loc.id)).json()

    ids = [r["id"] for r in body["rows"]]
    assert ids == [first.id, last.id]
    assert before.id not in ids and after.id not in ids


def test_default_dates_can_span_several_days(client: TestClient, db: Session, admin) -> None:
    loc, booking = _branch(db, "Hulimavu")
    _pay(db, booking.id, amount=100, at=_utc(21, 6))
    _pay(db, booking.id, amount=200, at=_utc(22, 6))
    db.commit()
    _login(client, admin.username)

    body = client.get(_url(loc.id, to="2099-11-22")).json()
    assert [r["amount_paise"] for r in body["rows"]] == [100, 200]


# --- Branch isolation (T9) ---------------------------------------------------
def test_only_the_selected_branch_is_included(client: TestClient, db: Session, admin) -> None:
    loc_a, booking_a = _branch(db, "Hulimavu")
    _loc_b, booking_b = _branch(db, "Ecity")
    mine = _pay(db, booking_a.id, amount=100, at=_utc(21, 6))
    _pay(db, booking_b.id, amount=999, at=_utc(21, 6))
    db.commit()
    _login(client, admin.username)

    body = client.get(_url(loc_a.id)).json()
    assert [r["id"] for r in body["rows"]] == [mine.id]
    assert body["summary"]["total_paise"] == 100


# --- Channel filter (T10) -----------------------------------------------------
def test_channel_filter_and_unspecified(client: TestClient, db: Session, admin) -> None:
    loc, booking = _branch(db, "Hulimavu")
    qr = _pay(db, booking.id, amount=100, at=_utc(21, 6), channel="shop_qr")
    pos = _pay(db, booking.id, amount=200, at=_utc(21, 7), method="card", channel="pos")
    old = _pay(db, booking.id, amount=300, at=_utc(21, 8), channel=None)
    db.commit()
    _login(client, admin.username)

    everything = client.get(_url(loc.id)).json()
    assert {r["id"] for r in everything["rows"]} == {qr.id, pos.id, old.id}

    only_pos = client.get(_url(loc.id, "&channel=pos")).json()
    assert [r["id"] for r in only_pos["rows"]] == [pos.id]

    two = client.get(_url(loc.id, "&channel=shop_qr&channel=pos")).json()
    assert {r["id"] for r in two["rows"]} == {qr.id, pos.id}

    unspecified = client.get(_url(loc.id, "&channel=unspecified")).json()
    assert [r["id"] for r in unspecified["rows"]] == [old.id]
    assert unspecified["rows"][0]["channel"] is None

    both = client.get(_url(loc.id, "&channel=pos&channel=unspecified")).json()
    assert {r["id"] for r in both["rows"]} == {pos.id, old.id}


def test_unknown_channel_filter_is_rejected(client: TestClient, db: Session, admin) -> None:
    loc, _booking = _branch(db, "Hulimavu")
    db.commit()
    _login(client, admin.username)
    assert client.get(_url(loc.id, "&channel=bitcoin")).status_code == 422


# --- Ordering (T11) -----------------------------------------------------------
def test_rows_are_ordered_by_time_then_id(client: TestClient, db: Session, admin) -> None:
    loc, booking = _branch(db, "Hulimavu")
    late = _pay(db, booking.id, amount=1, at=_utc(21, 9))
    same_a = _pay(db, booking.id, amount=2, at=_utc(21, 5))
    same_b = _pay(db, booking.id, amount=3, at=_utc(21, 5))
    db.commit()
    _login(client, admin.username)

    ids = [r["id"] for r in client.get(_url(loc.id)).json()["rows"]]
    assert ids == [same_a.id, same_b.id, late.id]


# --- Reversals (T12) ----------------------------------------------------------
def test_reversal_is_its_own_negative_row_and_original_is_flagged(
    client: TestClient, db: Session, admin
) -> None:
    loc, booking = _branch(db, "Hulimavu")
    original = _pay(db, booking.id, amount=50000, at=_utc(21, 5), channel="pos", method="card")
    reversal = _pay(
        db, booking.id, amount=-50000, at=_utc(21, 6), channel="pos", method="card",
        reverses=original.id, note="wrong amount", user_id=admin.id,
    )
    db.commit()
    _login(client, admin.username)

    body = client.get(_url(loc.id)).json()
    rows = {r["id"]: r for r in body["rows"]}
    assert rows[original.id]["is_voided"] is True
    assert rows[original.id]["is_reversal"] is False
    assert rows[reversal.id]["is_reversal"] is True
    assert rows[reversal.id]["amount_paise"] == -50000
    assert body["summary"]["total_paise"] == 0
    assert body["summary"]["by_channel"] == {"pos": 0}


def test_voided_flag_is_right_even_if_the_reversal_is_on_another_day(
    client: TestClient, db: Session, admin
) -> None:
    loc, booking = _branch(db, "Hulimavu")
    original = _pay(db, booking.id, amount=100, at=_utc(21, 5))
    _pay(db, booking.id, amount=-100, at=_utc(23, 5), reverses=original.id)
    db.commit()
    _login(client, admin.username)

    body = client.get(_url(loc.id)).json()  # only the 21st
    assert [r["id"] for r in body["rows"]] == [original.id]
    assert body["rows"][0]["is_voided"] is True


# --- Summary and paging (T13, T14) --------------------------------------------
def test_summary_covers_the_whole_range_not_just_the_page(
    client: TestClient, db: Session, admin
) -> None:
    loc, booking = _branch(db, "Hulimavu")
    for hour, amount, channel, method in [
        (1, 100, "shop_qr", "upi"),
        (2, 200, "shop_qr", "upi"),
        (3, 300, "pos", "card"),
        (4, 400, None, "upi"),
        (5, 500, "cash", "cash"),
    ]:
        _pay(db, booking.id, amount=amount, at=_utc(21, hour), channel=channel, method=method)
    db.commit()
    _login(client, admin.username)

    page_one = client.get(_url(loc.id, "&limit=2&offset=0")).json()
    assert [r["amount_paise"] for r in page_one["rows"]] == [100, 200]
    assert page_one["has_more"] is True
    assert page_one["total_rows"] == 5
    assert page_one["summary"]["total_paise"] == 1500
    assert page_one["summary"]["payment_count"] == 5
    assert page_one["summary"]["by_channel"] == {
        "shop_qr": 300, "pos": 300, "unspecified": 400, "cash": 500,
    }
    assert sum(page_one["summary"]["by_channel"].values()) == page_one["summary"]["total_paise"]

    page_three = client.get(_url(loc.id, "&limit=2&offset=4")).json()
    assert [r["amount_paise"] for r in page_three["rows"]] == [500]
    assert page_three["has_more"] is False
    assert page_three["summary"]["total_paise"] == 1500


def test_limit_is_bounded(client: TestClient, db: Session, admin) -> None:
    loc, _booking = _branch(db, "Hulimavu")
    db.commit()
    _login(client, admin.username)
    assert client.get(_url(loc.id, "&limit=0")).status_code == 422
    assert client.get(_url(loc.id, "&limit=501")).status_code == 422
    assert client.get(_url(loc.id, "&offset=-1")).status_code == 422


# --- Recorded by (T15) --------------------------------------------------------
def test_recorded_by_label(client: TestClient, db: Session, admin) -> None:
    loc, booking = _branch(db, "Hulimavu")
    staff = make_user(db, "staff", password="pw-123456", location_id=loc.id)
    by_user = _pay(db, booking.id, amount=1, at=_utc(21, 1), user_id=staff.id)
    online = _pay(
        db, booking.id, amount=2, at=_utc(21, 2), channel="cashfree", provider="cashfree"
    )
    migrated = _pay(db, booking.id, amount=3, at=_utc(21, 3), channel=None, note="migrated")
    unknown = _pay(db, booking.id, amount=4, at=_utc(21, 4), channel=None)
    db.commit()
    _login(client, admin.username)

    rows = {r["id"]: r for r in client.get(_url(loc.id)).json()["rows"]}
    assert rows[by_user.id]["recorded_by"] == staff.username
    assert rows[online.id]["recorded_by"] == "Cashfree"
    assert rows[migrated.id]["recorded_by"] == "Migrated"
    assert rows[unknown.id]["recorded_by"] == "Unknown user"


# --- Export (T16) -------------------------------------------------------------
def test_export_matches_the_list(client: TestClient, db: Session, admin) -> None:
    loc, booking = _branch(db, "Hulimavu")
    _pay(db, booking.id, amount=150000, at=_utc(21, 5), channel="shop_qr")
    _pay(db, booking.id, amount=250000, at=_utc(21, 6), method="card", channel="pos")
    db.commit()
    _login(client, admin.username)

    resp = client.get(
        f"/api/v1/admin/analytics/payment-history/export?location_id={loc.id}"
        "&date_from=2099-11-21"
    )
    assert resp.status_code == 200
    assert "spreadsheetml" in resp.headers["content-type"]
    sheet = load_workbook(BytesIO(resp.content)).active
    values = [[c.value for c in row] for row in sheet.iter_rows()]
    header, first, second = values[0], values[1], values[2]
    assert header[:6] == [
        "Date and time (IST)", "Booking reference", "Customer", "Channel", "Method",
        "Amount (Rs.)",
    ]
    assert (first[3], first[5]) == ("Shop QR", 1500.0)
    assert (second[3], second[4], second[5]) == ("POS machine", "Card", 2500.0)
    flat = [str(v) for row in values for v in row if v is not None]
    assert any(v.startswith("Total received (2 payments)") for v in flat)
    assert 4000.0 in [v for row in values for v in row]


def test_export_refuses_a_range_that_is_too_large(
    client: TestClient, db: Session, admin, monkeypatch: pytest.MonkeyPatch
) -> None:
    loc, booking = _branch(db, "Hulimavu")
    _pay(db, booking.id, amount=1, at=_utc(21, 5))
    _pay(db, booking.id, amount=2, at=_utc(21, 6))
    db.commit()
    monkeypatch.setattr(analytics_service, "EXPORT_MAX_ROWS", 1)
    _login(client, admin.username)

    resp = client.get(
        f"/api/v1/admin/analytics/payment-history/export?location_id={loc.id}"
        "&date_from=2099-11-21"
    )
    assert resp.status_code == 422


# --- Privacy (T17) ------------------------------------------------------------
def test_no_customer_contact_details_are_returned(
    client: TestClient, db: Session, admin
) -> None:
    loc, booking = _branch(db, "Hulimavu")
    _pay(db, booking.id, amount=100, at=_utc(21, 5))
    db.commit()
    _login(client, admin.username)

    resp = client.get(_url(loc.id))
    assert booking.phone not in resp.text
    assert booking.email not in resp.text
    assert "phone" not in resp.json()["rows"][0]
    assert "email" not in resp.json()["rows"][0]
