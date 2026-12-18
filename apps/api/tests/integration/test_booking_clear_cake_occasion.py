"""Removing a booking's cake or occasion on edit (real PostgreSQL).

Before the fix an edit could not clear either one: the form sent nothing when "None"
was chosen, and the API read "nothing" as "keep the current value". Now
``cake_id`` / ``occasion_id`` of ``0`` means remove; ``None`` still means unchanged.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import CurrentUser
from app.models.booking import Booking
from app.models.booking_event import BookingEvent
from app.models.booking_item import BookingItem
from app.schemas.booking import AdminBookingCreate, BookingUpdate
from app.services import booking as booking_service
from tests.factories import (
    future_date,
    make_cake,
    make_location,
    make_occasion,
    make_plan,
    make_slot,
    make_user,
)

pytestmark = pytest.mark.integration

_ORIGIN = {"Origin": "http://localhost:5173"}


def _admin(db: Session) -> CurrentUser:
    user = make_user(db, "admin", location_id=None)
    return CurrentUser(id=user.id, username=user.username, role="admin", location_id=None)


def _seed(db: Session):
    loc = make_location(db)
    plan = make_plan(db, loc.id, max_people_allowed=10)
    slot = make_slot(db, plan.id)
    cake = make_cake(db, loc.id, price_paise=60000)
    other_cake = make_cake(db, loc.id, price_paise=90000)
    occasion = make_occasion(db, loc.id, "Birthday")
    other_occasion = make_occasion(db, loc.id, "Anniversary")
    db.commit()
    return loc, plan, slot, cake, other_cake, occasion, other_occasion


def _book(db: Session, admin: CurrentUser, seeded, **extra) -> Booking:
    loc, plan, slot, *_ = seeded
    data = AdminBookingCreate(
        location_id=loc.id,
        plan_id=plan.id,
        slot_id=slot.id,
        booking_date=future_date(),
        booking_name="Priya S",
        phone="9876543210",
        email="p@example.com",
        people=2,
        special_decor=[],
        combos=[],
        **extra,
    )
    return booking_service.create_admin_booking(db, data, admin)


def _items(db: Session, booking_id: int, kind: str) -> list[BookingItem]:
    db.expire_all()
    return list(
        db.execute(
            select(BookingItem).where(
                BookingItem.booking_id == booking_id, BookingItem.kind == kind
            )
        ).scalars()
    )


# --- cake -----------------------------------------------------------------------------
def test_cake_id_zero_removes_the_cake_and_its_price(db: Session) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    cake = seeded[3]
    booking = _book(db, admin, seeded, cake_id=cake.id, cake_weight_half_kg=1)
    (line,) = _items(db, booking.id, "cake")
    original_total = booking.total_paise
    cake_price = line.price_paise  # read now: the line is deleted by the edit
    assert cake_price > 0

    updated = booking_service.update_booking(db, booking.id, BookingUpdate(cake_id=0), admin)

    assert _items(db, booking.id, "cake") == []
    assert updated.total_paise == original_total - cake_price


def test_removing_the_cake_is_written_to_the_booking_history(db: Session) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    booking = _book(db, admin, seeded, cake_id=seeded[3].id, cake_weight_half_kg=1)

    booking_service.update_booking(db, booking.id, BookingUpdate(cake_id=0), admin)

    db.expire_all()
    edits = [
        e
        for e in db.execute(
            select(BookingEvent).where(BookingEvent.booking_id == booking.id)
        ).scalars()
        if e.event_type == "edited"
    ]
    assert len(edits) == 1


def test_leaving_the_cake_out_keeps_the_cake(db: Session) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    cake = seeded[3]
    booking = _book(db, admin, seeded, cake_id=cake.id, cake_weight_half_kg=1)
    original_total = booking.total_paise

    updated = booking_service.update_booking(db, booking.id, BookingUpdate(people=3), admin)

    (line,) = _items(db, booking.id, "cake")
    assert line.item_id == cake.id
    assert updated.total_paise == original_total


def test_choosing_another_cake_replaces_it(db: Session) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    cake, other_cake = seeded[3], seeded[4]
    booking = _book(db, admin, seeded, cake_id=cake.id, cake_weight_half_kg=1)

    booking_service.update_booking(
        db, booking.id, BookingUpdate(cake_id=other_cake.id), admin
    )

    (line,) = _items(db, booking.id, "cake")
    assert line.item_id == other_cake.id


def test_removing_a_cake_from_a_booking_without_one_changes_nothing(db: Session) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    booking = _book(db, admin, seeded)
    original_total = booking.total_paise

    updated = booking_service.update_booking(db, booking.id, BookingUpdate(cake_id=0), admin)

    assert _items(db, booking.id, "cake") == []
    assert updated.total_paise == original_total


def test_a_negative_cake_or_occasion_id_is_refused() -> None:
    with pytest.raises(ValidationError):
        BookingUpdate(cake_id=-1)
    with pytest.raises(ValidationError):
        BookingUpdate(occasion_id=-1)


# --- occasion -----------------------------------------------------------------------------
def test_occasion_id_zero_removes_the_occasion(db: Session) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    booking = _book(db, admin, seeded, occasion_id=seeded[5].id)
    assert booking.occasion_id == seeded[5].id

    updated = booking_service.update_booking(
        db, booking.id, BookingUpdate(occasion_id=0), admin
    )

    assert updated.occasion_id is None
    db.expire_all()
    assert db.get(Booking, booking.id).occasion_id is None


def test_leaving_the_occasion_out_keeps_it(db: Session) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    booking = _book(db, admin, seeded, occasion_id=seeded[5].id)

    updated = booking_service.update_booking(db, booking.id, BookingUpdate(people=3), admin)

    assert updated.occasion_id == seeded[5].id


def test_choosing_another_occasion_replaces_it(db: Session) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    booking = _book(db, admin, seeded, occasion_id=seeded[5].id)

    updated = booking_service.update_booking(
        db, booking.id, BookingUpdate(occasion_id=seeded[6].id), admin
    )

    assert updated.occasion_id == seeded[6].id


# --- through the API ------------------------------------------------------------------------
def test_patch_with_cake_zero_removes_the_cake(client: TestClient, db: Session) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    booking = _book(
        db, admin, seeded, cake_id=seeded[3].id, cake_weight_half_kg=1,
        occasion_id=seeded[5].id,
    )
    original_total = booking.total_paise  # the test session shares this object
    login = client.post(
        "/api/v1/auth/login",
        json={"username": admin.username, "password": "pw-123456"},
        headers=_ORIGIN,
    )
    assert login.status_code == 200, login.text

    resp = client.patch(
        f"/api/v1/admin/bookings/{booking.id}",
        json={"cake_id": 0, "occasion_id": 0},
        headers=_ORIGIN,
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [i for i in body["items"] if i["kind"] == "cake"] == []
    assert body["occasion_id"] is None
    assert body["total_paise"] < original_total


def test_patch_with_a_negative_cake_id_is_a_validation_error(
    client: TestClient, db: Session
) -> None:
    admin = _admin(db)
    seeded = _seed(db)
    booking = _book(db, admin, seeded)
    client.post(
        "/api/v1/auth/login",
        json={"username": admin.username, "password": "pw-123456"},
        headers=_ORIGIN,
    )

    resp = client.patch(
        f"/api/v1/admin/bookings/{booking.id}", json={"cake_id": -5}, headers=_ORIGIN
    )

    assert resp.status_code == 422
