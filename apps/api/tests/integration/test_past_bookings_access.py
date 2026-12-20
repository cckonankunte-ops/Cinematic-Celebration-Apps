"""Who may see past bookings in the Bookings page (real PostgreSQL).

Admins always see every date. Staff and receptionists see only today (IST) and later,
unless an admin ticked "can view past bookings" for them. The rule is applied on the
server, on top of every date filter and the text search, and takes effect on the
user's next request. Covers the checkbox on the users API and the effective
``can_view_past_bookings`` answer returned by login and ``/auth/me``.
"""

from __future__ import annotations

import importlib.util
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.user import User
from app.services import booking as booking_service
from app.services.booking import can_view_past_bookings
from tests.factories import (
    make_booking,
    make_location,
    make_plan,
    make_slot,
    make_user,
)

pytestmark = pytest.mark.integration

_ORIGIN = {"Origin": "http://localhost:5173"}
LIST = "/api/v1/admin/bookings"


def _today() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


@pytest.fixture(autouse=True)
def _noon_today(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the clock to noon IST today, so the grace after a booking closes (which
    only matters in the early hours) never changes what these tests expect."""
    noon = datetime.combine(_today(), time(12, 0), tzinfo=ZoneInfo("Asia/Kolkata"))
    monkeypatch.setattr(booking_service, "_now_ist", lambda: noon)


def _login(client: TestClient, username: str) -> dict:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "pw-123456"},
        headers=_ORIGIN,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _seed(db: Session):
    """One branch with bookings 30 days ago, yesterday, today and tomorrow."""
    loc = make_location(db)
    plan = make_plan(db, loc.id, max_people_allowed=10)
    slot = make_slot(db, plan.id)
    today = _today()
    refs = {}
    for label, day, phone in (
        ("old", today - timedelta(days=30), "9111111111"),
        ("yesterday", today - timedelta(days=1), "9222222222"),
        ("today", today, "9333333333"),
        ("tomorrow", today + timedelta(days=1), "9444444444"),
    ):
        booking = make_booking(
            db,
            location_id=loc.id,
            plan_id=plan.id,
            slot_id=slot.id,
            booking_date=day,
            phone=phone,
        )
        refs[label] = booking.booking_reference
    db.commit()
    return loc, refs


def _list(client: TestClient, location_id: int, **params) -> dict:
    resp = client.get(LIST, params={"location_id": location_id, **params}, headers=_ORIGIN)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _refs(page: dict) -> set[str]:
    return {item["booking_reference"] for item in page["items"]}


def _as(client: TestClient, db: Session, role: str, loc_id: int, *, past: bool = False) -> User:
    user = make_user(db, role, location_id=None if role == "admin" else loc_id)
    user.can_view_past_bookings = past
    db.commit()
    _login(client, user.username)
    return user


# --- without the permission ---------------------------------------------------------------
@pytest.mark.parametrize("role", ["staff", "receptionist"])
def test_without_the_checkbox_only_today_and_later_are_listed(
    client: TestClient, db: Session, role: str
) -> None:
    loc, refs = _seed(db)
    _as(client, db, role, loc.id)

    page = _list(client, loc.id)

    assert _refs(page) == {refs["today"], refs["tomorrow"]}
    assert page["total"] == 2


@pytest.mark.parametrize(
    "params",
    [
        {"date": "yesterday"},
        {"date_from": "yesterday", "date_to": "yesterday"},
        {"date_to": "yesterday"},
        {"date_from": "old", "date_to": "yesterday"},
    ],
)
def test_without_the_checkbox_a_past_only_filter_is_empty(
    client: TestClient, db: Session, params: dict
) -> None:
    loc, _ = _seed(db)
    _as(client, db, "staff", loc.id)
    days = {"yesterday": _today() - timedelta(days=1), "old": _today() - timedelta(days=30)}
    query = {key: days[value].isoformat() for key, value in params.items()}

    page = _list(client, loc.id, **query)

    assert page["items"] == [] and page["total"] == 0


def test_without_the_checkbox_a_range_from_the_past_is_cut_at_today(
    client: TestClient, db: Session
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)
    start = (_today() - timedelta(days=30)).isoformat()
    end = (_today() + timedelta(days=1)).isoformat()

    page = _list(client, loc.id, date_from=start, date_to=end)

    assert _refs(page) == {refs["today"], refs["tomorrow"]}


def test_without_the_checkbox_today_is_included(client: TestClient, db: Session) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)

    page = _list(client, loc.id, date=_today().isoformat())

    assert _refs(page) == {refs["today"]}


def test_without_the_checkbox_search_cannot_find_a_past_booking(
    client: TestClient, db: Session
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)

    by_phone = _list(client, loc.id, q="9111111111", search_in="phone")
    by_ref = _list(client, loc.id, q=refs["old"], search_in="booking_ref")
    on_a_future_booking = _list(client, loc.id, q="9444444444", search_in="phone")

    assert by_phone["total"] == 0 and by_ref["total"] == 0
    assert _refs(on_a_future_booking) == {refs["tomorrow"]}


def test_the_default_listing_pages_count_only_visible_bookings(
    client: TestClient, db: Session
) -> None:
    loc, _ = _seed(db)
    _as(client, db, "staff", loc.id)

    page = _list(client, loc.id, limit=1)

    assert page["total"] == 2 and len(page["items"]) == 1


# --- with the permission ---------------------------------------------------------------------
@pytest.mark.parametrize("role", ["staff", "receptionist"])
def test_with_the_checkbox_every_date_is_listed(
    client: TestClient, db: Session, role: str
) -> None:
    loc, refs = _seed(db)
    _as(client, db, role, loc.id, past=True)

    page = _list(client, loc.id)

    assert _refs(page) == set(refs.values())
    assert page["total"] == 4


def test_with_the_checkbox_a_past_day_can_be_selected(
    client: TestClient, db: Session
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id, past=True)

    page = _list(client, loc.id, date=(_today() - timedelta(days=1)).isoformat())

    assert _refs(page) == {refs["yesterday"]}


def test_an_admin_sees_every_date_whatever_the_flag_says(
    client: TestClient, db: Session
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "admin", loc.id, past=False)

    page = _list(client, loc.id)

    assert _refs(page) == set(refs.values())


def test_the_checkbox_does_not_widen_branch_access(client: TestClient, db: Session) -> None:
    loc, _ = _seed(db)
    other = make_location(db)
    db.commit()
    _as(client, db, "staff", loc.id, past=True)

    resp = client.get(LIST, params={"location_id": other.id}, headers=_ORIGIN)

    assert resp.status_code == 403


def test_a_change_applies_on_the_next_request_without_logging_in_again(
    client: TestClient, db: Session
) -> None:
    loc, refs = _seed(db)
    user = _as(client, db, "staff", loc.id)
    assert _refs(_list(client, loc.id)) == {refs["today"], refs["tomorrow"]}

    user.can_view_past_bookings = True
    db.commit()
    assert _refs(_list(client, loc.id)) == set(refs.values())

    user.can_view_past_bookings = False
    db.commit()
    assert _refs(_list(client, loc.id)) == {refs["today"], refs["tomorrow"]}


# --- the checkbox on the users API (admin only) -----------------------------------------------
def test_new_users_start_without_past_booking_access(db: Session) -> None:
    loc = make_location(db)
    user = make_user(db, "staff", location_id=loc.id)
    db.commit()
    db.refresh(user)

    assert user.can_view_past_bookings is False


def test_an_admin_can_create_a_user_with_and_without_the_checkbox(
    client: TestClient, db: Session
) -> None:
    loc = make_location(db)
    _as(client, db, "admin", loc.id)

    plain = client.post(
        "/api/v1/admin/users",
        json={"username": "desk-a", "password": "long-enough-1", "role": "staff",
              "location_id": loc.id},
        headers=_ORIGIN,
    )
    allowed = client.post(
        "/api/v1/admin/users",
        json={"username": "desk-b", "password": "long-enough-1", "role": "receptionist",
              "location_id": loc.id, "can_view_past_bookings": True},
        headers=_ORIGIN,
    )

    assert plain.status_code == 201 and plain.json()["can_view_past_bookings"] is False
    assert allowed.status_code == 201 and allowed.json()["can_view_past_bookings"] is True


def test_an_admin_can_tick_and_untick_the_checkbox(client: TestClient, db: Session) -> None:
    loc = make_location(db)
    target = make_user(db, "staff", location_id=loc.id)
    db.commit()
    _as(client, db, "admin", loc.id)
    url = f"/api/v1/admin/users/{target.id}"

    on = client.patch(url, json={"can_view_past_bookings": True}, headers=_ORIGIN)
    other_edit = client.patch(url, json={"is_active": True}, headers=_ORIGIN)
    off = client.patch(url, json={"can_view_past_bookings": False}, headers=_ORIGIN)

    assert on.status_code == 200 and on.json()["can_view_past_bookings"] is True
    # An edit that does not mention the checkbox leaves it as it was.
    assert other_edit.json()["can_view_past_bookings"] is True
    assert off.json()["can_view_past_bookings"] is False
    listed = client.get("/api/v1/admin/users", headers=_ORIGIN).json()
    assert {u["id"]: u["can_view_past_bookings"] for u in listed}[target.id] is False


@pytest.mark.parametrize("role", ["staff", "receptionist"])
def test_staff_cannot_change_their_own_access(
    client: TestClient, db: Session, role: str
) -> None:
    loc = make_location(db)
    user = _as(client, db, role, loc.id)

    resp = client.patch(
        f"/api/v1/admin/users/{user.id}",
        json={"can_view_past_bookings": True},
        headers=_ORIGIN,
    )

    assert resp.status_code == 403
    db.expire_all()
    assert db.get(User, user.id).can_view_past_bookings is False


# --- what login and /auth/me tell the app -----------------------------------------------------
@pytest.mark.parametrize(
    ("role", "flag", "expected"),
    [
        ("staff", False, False),
        ("staff", True, True),
        ("receptionist", False, False),
        ("receptionist", True, True),
        ("admin", False, True),
        ("admin", True, True),
    ],
)
def test_login_and_me_return_the_effective_permission(
    client: TestClient, db: Session, role: str, flag: bool, expected: bool
) -> None:
    loc = make_location(db)
    user = make_user(db, role, location_id=None if role == "admin" else loc.id)
    user.can_view_past_bookings = flag
    db.commit()

    logged_in = _login(client, user.username)
    me = client.get("/api/v1/auth/me", headers=_ORIGIN).json()

    assert logged_in["can_view_past_bookings"] is expected
    assert me["can_view_past_bookings"] is expected


# --- the rule itself, and the migration ------------------------------------------------------
@pytest.mark.parametrize(
    ("role", "allowed", "expected"),
    [
        ("admin", False, True),
        ("admin", True, True),
        ("staff", False, False),
        ("staff", True, True),
        ("receptionist", False, False),
        ("receptionist", True, True),
    ],
)
def test_the_rule(role: str, allowed: bool, expected: bool) -> None:
    assert can_view_past_bookings(role, allowed) is expected


def test_the_migration_follows_the_meta_server_events_migration() -> None:
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "0031_add_user_can_view_past_bookings.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0031", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (module.revision, module.down_revision) == ("0031", "0030")
