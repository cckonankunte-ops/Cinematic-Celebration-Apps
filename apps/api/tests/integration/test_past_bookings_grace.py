"""Past bookings stay visible for 4 hours after they close (real PostgreSQL).

Staff and receptionists without past-booking access see today and later, plus any
booking that closed less than ``PAST_BOOKING_GRACE_HOURS`` (4) ago. This keeps an
overnight booking, such as 11 PM to 1 AM dated the day it starts, in the list after
midnight. The clock is pinned to chosen moments so every case is exact.
"""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.services import booking as booking_service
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
IST = ZoneInfo("Asia/Kolkata")
D = date(2026, 12, 17)  # the day the overnight booking starts
D1 = date(2026, 12, 18)  # the day it ends (1 AM)
D2 = date(2026, 12, 19)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=IST)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    """Set what the API thinks 'now' is (Asia/Kolkata)."""

    def set_now(value: datetime) -> None:
        monkeypatch.setattr(booking_service, "_now_ist", lambda: value)

    return set_now


def _login(client: TestClient, username: str) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "pw-123456"},
        headers=_ORIGIN,
    )
    assert resp.status_code == 200, resp.text


def _as(client: TestClient, db: Session, role: str, loc_id: int, *, past: bool = False) -> None:
    user = make_user(db, role, location_id=None if role == "admin" else loc_id)
    user.can_view_past_bookings = past
    db.commit()
    _login(client, user.username)


def _add(
    db: Session,
    loc,
    plan,
    slot,
    day: date,
    *,
    start: time | None,
    minutes: int | None,
    extra: int = 0,
    phone: str,
) -> str:
    booking = make_booking(
        db,
        location_id=loc.id,
        plan_id=plan.id,
        slot_id=slot.id,
        booking_date=day,
        phone=phone,
    )
    booking.start_time = start
    booking.duration_minutes = minutes
    booking.extra_minutes = extra
    db.flush()
    return booking.booking_reference


def _seed(db: Session):
    """One branch with an overnight booking and some neighbours."""
    loc = make_location(db)
    plan = make_plan(db, loc.id, max_people_allowed=10)
    s1 = make_slot(db, plan.id, description="s1", sort_order=1)
    s2 = make_slot(db, plan.id, description="s2", sort_order=2)
    s3 = make_slot(db, plan.id, description="s3", sort_order=3)
    refs = {
        # 11 PM to 1 AM: dated D, closes 01:00 on D1.
        "midnight": _add(db, loc, plan, s1, D, start=time(23, 0), minutes=120, phone="9100000001"),
        # 3 PM to 6 PM on D: closed long before midnight.
        "evening": _add(db, loc, plan, s2, D, start=time(15, 0), minutes=180, phone="9100000002"),
        # An old row with no start time or length saved: only its date is known.
        "legacy": _add(db, loc, plan, s3, D, start=None, minutes=None, phone="9100000003"),
        "today": _add(db, loc, plan, s1, D1, start=time(10, 0), minutes=60, phone="9100000004"),
        "later": _add(db, loc, plan, s1, D2, start=time(10, 0), minutes=60, phone="9100000005"),
    }
    db.commit()
    return loc, refs


def _visible(client: TestClient, loc_id: int, **params) -> set[str]:
    resp = client.get(LIST, params={"location_id": loc_id, **params}, headers=_ORIGIN)
    assert resp.status_code == 200, resp.text
    return {item["booking_reference"] for item in resp.json()["items"]}


def _names(refs: dict[str, str], found: set[str]) -> set[str]:
    return {name for name, ref in refs.items() if ref in found}


# --- the overnight booking ---------------------------------------------------------------
def test_an_overnight_booking_is_listed_after_midnight(
    client: TestClient, db: Session, clock
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)
    clock(at(D1, 0, 30))  # 30 minutes into the next day, the booking is still running

    found = _names(refs, _visible(client, loc.id))

    assert "midnight" in found
    assert {"today", "later"} <= found


def test_a_booking_that_closed_hours_ago_is_not_listed(
    client: TestClient, db: Session, clock
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)
    clock(at(D1, 0, 30))  # the 3 PM to 6 PM booking closed 6.5 hours ago

    assert "evening" not in _names(refs, _visible(client, loc.id))


@pytest.mark.parametrize(
    ("hour", "minute", "listed"),
    [
        (1, 0, True),  # the moment it closes
        (3, 0, True),
        (4, 59, True),  # 3 hours 59 minutes after it closed
        (5, 0, True),  # exactly 4 hours after: still listed
        (5, 1, False),  # one minute later: gone
        (9, 0, False),
    ],
)
def test_it_stays_for_four_hours_after_closing(
    client: TestClient, db: Session, clock, hour: int, minute: int, listed: bool
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)
    clock(at(D1, hour, minute))

    found = _names(refs, _visible(client, loc.id))

    assert ("midnight" in found) is listed


def test_extra_time_extends_how_long_it_stays(client: TestClient, db: Session, clock) -> None:
    loc = make_location(db)
    plan = make_plan(db, loc.id, max_people_allowed=10)
    slot = make_slot(db, plan.id)
    # 11 PM + 2 hours + 1 hour of extra time = closes 02:00.
    ref = _add(db, loc, plan, slot, D, start=time(23, 0), minutes=120, extra=60,
               phone="9100000001")
    db.commit()
    _as(client, db, "staff", loc.id)

    clock(at(D1, 5, 30))  # 3.5 hours after 02:00
    assert ref in _visible(client, loc.id)
    clock(at(D1, 6, 1))  # just over 4 hours after 02:00
    assert ref not in _visible(client, loc.id)


def test_a_booking_without_a_saved_time_falls_back_to_four_hours_into_the_day(
    client: TestClient, db: Session, clock
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)

    clock(at(D1, 3, 59))  # (now - 4h) is still on D
    assert refs["legacy"] in _visible(client, loc.id)
    clock(at(D1, 4, 0))  # (now - 4h) is midnight of D1
    assert refs["legacy"] not in _visible(client, loc.id)


def test_todays_and_later_bookings_are_listed_at_any_time(
    client: TestClient, db: Session, clock
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)

    for now in (at(D1, 0, 0), at(D1, 12, 0), at(D1, 23, 59)):
        clock(now)
        assert {"today", "later"} <= _names(refs, _visible(client, loc.id))


def test_the_grace_follows_the_setting(
    client: TestClient, db: Session, clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)
    clock(at(D1, 2, 30))  # 1.5 hours after it closed

    assert refs["midnight"] in _visible(client, loc.id)
    monkeypatch.setattr(booking_service, "PAST_BOOKING_GRACE_HOURS", 1)
    assert refs["midnight"] not in _visible(client, loc.id)


# --- filters and search --------------------------------------------------------------------
def test_picking_yesterdays_date_after_midnight_shows_the_overnight_booking(
    client: TestClient, db: Session, clock
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)
    clock(at(D1, 0, 30))

    found = _names(refs, _visible(client, loc.id, date=D.isoformat()))

    assert found == {"midnight", "legacy"}  # D's bookings that are still visible


def test_picking_yesterdays_date_later_in_the_day_shows_nothing(
    client: TestClient, db: Session, clock
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)
    clock(at(D1, 12, 0))

    assert _visible(client, loc.id, date=D.isoformat()) == set()


def test_search_finds_the_overnight_booking_but_not_a_closed_one(
    client: TestClient, db: Session, clock
) -> None:
    loc, refs = _seed(db)
    _as(client, db, "staff", loc.id)
    clock(at(D1, 0, 30))

    found_midnight = _visible(client, loc.id, q="9100000001", search_in="phone")
    found_evening = _visible(client, loc.id, q="9100000002", search_in="phone")

    assert found_midnight == {refs["midnight"]}
    assert found_evening == set()


# --- who it applies to ---------------------------------------------------------------------
@pytest.mark.parametrize("role", ["staff", "receptionist"])
def test_it_applies_to_staff_and_receptionists(
    client: TestClient, db: Session, clock, role: str
) -> None:
    loc, refs = _seed(db)
    _as(client, db, role, loc.id)
    clock(at(D1, 0, 30))

    found = _names(refs, _visible(client, loc.id))

    assert found == {"midnight", "legacy", "today", "later"}


@pytest.mark.parametrize(("role", "past"), [("admin", False), ("staff", True)])
def test_admins_and_staff_with_access_still_see_every_date(
    client: TestClient, db: Session, clock, role: str, past: bool
) -> None:
    loc, refs = _seed(db)
    _as(client, db, role, loc.id, past=past)
    clock(at(D1, 9, 0))  # long after everything on D closed

    assert _names(refs, _visible(client, loc.id)) == set(refs)
