"""Meta server events, part 2: what gets queued (real PostgreSQL, fake gateway).

Covers part2-requirements R3 to R5, R9 and R11.3 to R11.7:

- Lead: once per person; the same id goes to the browser; bots, refused requests,
  staff work and "off" queue nothing.
- Purchase: one per booking, only for verified money, from every path that
  confirms a Cashfree payment (webhook, status check, expiry job), including a
  customer who pays and never returns to the booking page.
- A failure inside tracking never changes the booking, enquiry or payment.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import GatewayUnavailableError
from app.core.security import CurrentUser
from app.models.booking import Booking
from app.models.lead import Lead
from app.models.meta_event import MetaContext, MetaEvent
from app.models.meta_settings import MetaSettings
from app.schemas.payment import PaymentCreate
from app.services import meta_tracking
from app.services import payment_gateway as pg
from app.services import payments as payments_service
from tests.factories import future_date, make_location, make_plan, make_slot, make_user
from tests.integration.test_payment_gateway import (
    ACCOUNT,
    FakeProvider,
    fire,
    gateway_booking,
    gw_payment,
    install_fake_gateway,
    order_for,
    settle,
)

pytestmark = pytest.mark.integration

_ORIGIN = {"Origin": "http://localhost:5173", "User-Agent": "Mozilla/5.0 Test"}
PIXEL = "1044754388639823"
PHONE = "9876543210"
FBP = "fb.1.1558571054389.1098115397"


# --- helpers -----------------------------------------------------------------------------
@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    """Cashfree replaced by the payment tests' fake gateway."""
    return install_fake_gateway(monkeypatch)


@pytest.fixture
def server_on(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tracking and server events on, with a token in the environment."""
    monkeypatch.setattr(settings, "META_CAPI_ACCESS_TOKEN", "test-token-value")
    db.add(MetaSettings(id=1, enabled=True, pixel_id=PIXEL, server_enabled=True))
    db.commit()


def queued(db: Session, name: str | None = None) -> list[MetaEvent]:
    db.expire_all()
    stmt = select(MetaEvent).order_by(MetaEvent.id)
    if name is not None:
        stmt = stmt.where(MetaEvent.event_name == name)
    return list(db.execute(stmt).scalars())


def _seed(db: Session) -> tuple[int, int, int]:
    loc = make_location(db)
    plan = make_plan(db, loc.id, max_people_allowed=10)
    slot = make_slot(db, plan.id)
    db.commit()
    return loc.id, plan.id, slot.id


def _booking_body(loc_id: int, plan_id: int, slot_id: int, **extra) -> dict:
    return {
        "location_id": loc_id,
        "plan_id": plan_id,
        "slot_id": slot_id,
        "booking_date": future_date().isoformat(),
        "booking_name": "Priya S",
        "phone": PHONE,
        "email": "Priya@Example.com",
        "people": 4,
        "special_decor": [],
        "combos": [],
        **extra,
    }


def _enquire(client: TestClient, loc_id: int, **extra):
    body = {
        "source": "homepage_form",
        "location_id": loc_id,
        "phone": PHONE,
        "name": "Priya",
        **extra,
    }
    return client.post("/api/v1/public/enquiries", json=body, headers=_ORIGIN)


def _step1(client: TestClient, loc_id: int, **extra):
    body = {"location_id": loc_id, "phone": PHONE, **extra}
    return client.post("/api/v1/public/leads", json=body, headers=_ORIGIN)


def _book(client: TestClient, ids: tuple[int, int, int], **extra):
    return client.post(
        "/api/v1/public/bookings", json=_booking_body(*ids, **extra), headers=_ORIGIN
    )


def website_booking(db: Session, **kwargs) -> Booking:
    """A gateway booking marked as made on the website (it has a context row)."""
    booking = gateway_booking(db, **kwargs)
    db.add(MetaContext(booking_id=booking.id, fbp=FBP, client_ip="1.2.3.4"))
    db.commit()
    return booking


# --- Lead ------------------------------------------------------------------------------------
def test_an_enquiry_queues_one_lead_and_returns_its_id(
    client: TestClient, db: Session, server_on: None
) -> None:
    loc_id, _, _ = _seed(db)

    resp = _enquire(client, loc_id, meta={"fbp": FBP, "source_url": "https://x.in/?a=1"})

    assert resp.status_code == 201
    lead_event_id = resp.json()["lead_event_id"]
    assert lead_event_id and lead_event_id.startswith("lead-")
    rows = queued(db, "Lead")
    assert [r.event_id for r in rows] == [lead_event_id]
    payload = rows[0].payload
    assert payload["event_source_url"] == "https://x.in/"
    assert payload["user_data"]["fbp"] == FBP
    assert payload["user_data"]["client_user_agent"] == "Mozilla/5.0 Test"
    assert "ph" in payload["user_data"] and "em" not in payload["user_data"]
    assert PHONE not in str(payload)


def test_an_enquiry_email_is_sent_hashed(
    client: TestClient, db: Session, server_on: None
) -> None:
    loc_id, _, _ = _seed(db)
    _enquire(client, loc_id, source="contact_form", email="Priya@Example.com")
    payload = queued(db, "Lead")[0].payload
    assert len(payload["user_data"]["em"][0]) == 64
    assert "priya" not in str(payload).lower()


def test_the_same_person_enquiring_twice_is_one_lead(
    client: TestClient, db: Session, server_on: None
) -> None:
    loc_id, _, _ = _seed(db)
    first = _enquire(client, loc_id).json()["lead_event_id"]
    second = _enquire(client, loc_id, source="contact_form").json()["lead_event_id"]

    assert first == second
    assert len(queued(db, "Lead")) == 1


def test_step1_queues_one_lead_however_often_it_is_updated(
    client: TestClient, db: Session, server_on: None
) -> None:
    loc_id, _, _ = _seed(db)
    first = _step1(client, loc_id).json()
    again = _step1(client, loc_id, lead_token=first["lead_token"], name="Priya").json()

    assert first["lead_event_id"] == again["lead_event_id"]
    assert len(queued(db, "Lead")) == 1


def test_a_booking_request_reuses_the_step1_lead(
    client: TestClient, db: Session, server_on: None
) -> None:
    ids = _seed(db)
    step1 = _step1(client, ids[0]).json()

    resp = _book(client, ids, lead_token=step1["lead_token"])

    assert resp.status_code == 201
    assert resp.json()["lead_event_id"] == step1["lead_event_id"]
    assert len(queued(db, "Lead")) == 1


def test_a_booking_request_without_step1_queues_one_lead(
    client: TestClient, db: Session, server_on: None
) -> None:
    ids = _seed(db)

    resp = _book(client, ids)

    lead_event_id = resp.json()["lead_event_id"]
    rows = queued(db, "Lead")
    assert [r.event_id for r in rows] == [lead_event_id]
    booking = db.execute(select(Booking)).scalar_one()
    assert db.execute(
        select(MetaContext).where(MetaContext.booking_id == booking.id)
    ).scalar_one_or_none() is not None  # marked as a website booking


def test_a_bot_queues_nothing_and_gets_no_id(
    client: TestClient, db: Session, server_on: None
) -> None:
    loc_id, _, _ = _seed(db)
    resp = _enquire(client, loc_id, website="http://spam.example")
    assert resp.status_code == 201 and resp.json()["lead_event_id"] is None
    assert queued(db) == []


def test_a_refused_booking_queues_nothing(
    client: TestClient, db: Session, server_on: None
) -> None:
    ids = _seed(db)
    assert _book(client, ids).status_code == 201
    before = len(queued(db))

    conflict = _book(client, ids, phone="9123456780")  # same slot: 409

    assert conflict.status_code == 409
    assert len(queued(db)) == before


def test_an_invalid_request_queues_nothing(
    client: TestClient, db: Session, server_on: None
) -> None:
    loc_id, _, _ = _seed(db)
    assert _enquire(client, loc_id, phone="12345").status_code == 422
    assert queued(db) == []


def test_a_bad_meta_value_is_dropped_not_refused(
    client: TestClient, db: Session, server_on: None
) -> None:
    loc_id, _, _ = _seed(db)
    resp = _enquire(client, loc_id, meta={"fbp": "not-a-cookie", "fbc": 42})
    assert resp.status_code == 201
    assert "fbp" not in queued(db, "Lead")[0].payload["user_data"]


def test_with_server_events_off_nothing_is_queued_but_the_id_is_returned(
    client: TestClient, db: Session
) -> None:
    loc_id, _, _ = _seed(db)
    resp = _enquire(client, loc_id)
    assert resp.json()["lead_event_id"].startswith("lead-")  # the browser still needs it
    assert queued(db) == []
    assert db.execute(select(MetaContext)).first() is None  # no IP kept either


def test_without_the_token_nothing_is_queued(
    client: TestClient, db: Session, server_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "META_CAPI_ACCESS_TOKEN", "")
    loc_id, _, _ = _seed(db)
    _enquire(client, loc_id)
    assert queued(db) == []


def test_a_tracking_failure_never_breaks_the_enquiry_or_booking(
    client: TestClient, db: Session, server_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_inp):
        raise RuntimeError("boom")

    monkeypatch.setattr(meta_tracking, "build_event", broken)
    ids = _seed(db)

    assert _enquire(client, ids[0]).status_code == 201
    assert _book(client, ids).status_code == 201
    assert queued(db) == []
    assert db.execute(select(Booking)).scalar_one().status == "pending"
    assert db.execute(select(Lead)).scalars().first() is not None


# --- Purchase: verified money only, one per booking ---------------------------------------
def purchases(db: Session) -> list[MetaEvent]:
    return queued(db, "Purchase")


def test_a_confirmed_webhook_queues_the_purchase_with_the_browser_id(
    db: Session, fake, server_on: None
) -> None:
    booking = website_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())

    pg.handle_webhook(
        db, account_key=ACCOUNT, raw_body=fire(fake, order, "success", gw_payment()), headers={}
    )

    rows = purchases(db)
    assert [r.event_id for r in rows] == [f"purchase-{booking.public_token}"]
    assert rows[0].payload["custom_data"]["value"] == 500.0
    assert rows[0].payload["custom_data"]["currency"] == "INR"
    assert rows[0].payment_id is not None and rows[0].booking_id == booking.id


def test_the_same_payment_reported_again_queues_nothing_more(
    db: Session, fake, server_on: None
) -> None:
    booking = website_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())
    body = fire(fake, order, "success", gw_payment())

    pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})
    pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})  # retry
    pg.confirm_paid(db, order=order, payment=gw_payment())  # reconcile
    db.commit()

    assert len(purchases(db)) == 1


def test_an_unconfirmed_webhook_queues_nothing(db: Session, fake, server_on: None) -> None:
    booking = website_booking(db)
    order = order_for(db, booking)  # the gateway does not show it paid
    body = fire(fake, order, "success", gw_payment())

    with pytest.raises(GatewayUnavailableError):
        pg.handle_webhook(db, account_key=ACCOUNT, raw_body=body, headers={})
    db.rollback()

    assert purchases(db) == []


@pytest.mark.parametrize("kind", ["failed", "dropped"])
def test_a_failed_or_dropped_payment_queues_nothing(
    db: Session, fake, server_on: None, kind: str
) -> None:
    booking = website_booking(db)
    order = order_for(db, booking)
    pg.handle_webhook(
        db,
        account_key=ACCOUNT,
        raw_body=fire(fake, order, kind, gw_payment(status=kind)),
        headers={},
    )
    assert purchases(db) == []


def test_a_late_payment_flagged_for_refund_queues_nothing(
    db: Session, fake, server_on: None
) -> None:
    booking = website_booking(db, status="rejected")
    order = order_for(db, booking)

    outcome = pg.confirm_paid(db, order=order, payment=gw_payment())
    db.commit()

    assert outcome.status == "needs_refund"
    assert purchases(db) == []


def test_a_second_online_payment_does_not_count_twice(
    db: Session, fake, server_on: None
) -> None:
    booking = website_booking(db, advance=100000)
    order = order_for(db, booking, amount=100000)
    pg.confirm_paid(db, order=order, payment=gw_payment("p1", amount=50000))  # part
    pg.confirm_paid(db, order=order, payment=gw_payment("p2", amount=50000))  # rest
    db.commit()

    rows = purchases(db)
    assert len(rows) == 1
    assert rows[0].payload["custom_data"]["value"] == 500.0  # the first payment


def test_a_balance_paid_at_the_venue_does_not_count_twice(
    db: Session, fake, server_on: None
) -> None:
    booking = website_booking(db)
    order = order_for(db, booking)
    pg.confirm_paid(db, order=order, payment=gw_payment())
    db.commit()
    admin = make_user(db, "admin")
    db.commit()
    actor = CurrentUser(id=admin.id, username=admin.username, role="admin", location_id=None)

    payments_service.record_payment(
        db, booking.id, PaymentCreate(method="cash", channel="cash", amount_paise=350000), actor
    )

    assert len(purchases(db)) == 1


def test_a_manual_upi_first_payment_on_a_website_booking_counts(
    db: Session, fake, server_on: None
) -> None:
    booking = website_booking(db)
    booking.payment_mode = "manual"
    db.commit()
    admin = make_user(db, "admin")
    db.commit()
    actor = CurrentUser(id=admin.id, username=admin.username, role="admin", location_id=None)

    payments_service.record_payment(
        db,
        booking.id,
        PaymentCreate(method="upi", channel="advance_qr", amount_paise=50000),
        actor,
    )

    assert [r.event_id for r in purchases(db)] == [f"purchase-{booking.public_token}"]


def test_a_staff_booking_never_counts(db: Session, fake, server_on: None) -> None:
    booking = gateway_booking(db)  # no context row: not a website booking
    booking.payment_mode = "manual"
    db.commit()
    admin = make_user(db, "admin")
    db.commit()
    actor = CurrentUser(id=admin.id, username=admin.username, role="admin", location_id=None)

    payments_service.record_payment(
        db, booking.id, PaymentCreate(method="cash", channel="cash", amount_paise=50000), actor
    )

    assert purchases(db) == []


def test_a_replacement_after_a_void_does_not_count_again(
    db: Session, fake, server_on: None
) -> None:
    booking = website_booking(db)
    booking.payment_mode = "manual"
    db.commit()
    admin = make_user(db, "admin")
    db.commit()
    actor = CurrentUser(id=admin.id, username=admin.username, role="admin", location_id=None)
    first = payments_service.record_payment(
        db, booking.id, PaymentCreate(method="upi", channel="shop_qr", amount_paise=50000), actor
    )

    payments_service.void_payment(db, booking.id, first.id, reason="wrong amount", actor=actor)
    payments_service.record_payment(
        db, booking.id, PaymentCreate(method="upi", channel="shop_qr", amount_paise=60000), actor
    )

    assert len(purchases(db)) == 1


def test_a_purchase_failure_never_breaks_the_payment(
    db: Session, fake, server_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_inp):
        raise RuntimeError("boom")

    monkeypatch.setattr(meta_tracking, "build_event", broken)
    booking = website_booking(db)
    order = order_for(db, booking)

    outcome = pg.confirm_paid(db, order=order, payment=gw_payment())
    db.commit()

    db.refresh(booking)
    assert outcome.status == "accepted" and booking.status == "accepted"
    assert purchases(db) == []


# --- R9: the customer pays and never comes back ----------------------------------------------
def test_paid_and_never_returned_the_webhook_alone_sends_the_purchase(
    db: Session, fake, server_on: None
) -> None:
    """No status-page visit at all: the webhook is enough."""
    booking = website_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())

    pg.handle_webhook(
        db, account_key=ACCOUNT, raw_body=fire(fake, order, "success", gw_payment()), headers={}
    )

    assert [r.event_id for r in purchases(db)] == [f"purchase-{booking.public_token}"]


def test_paid_and_never_returned_the_expiry_job_finds_it(
    db: Session, fake, server_on: None
) -> None:
    """No webhook and no page visit: the expiry job's check confirms the payment."""
    booking = website_booking(db)
    booking.hold_expires_at = datetime.now(UTC) - timedelta(
        minutes=settings.GATEWAY_GRACE_MINUTES + 1
    )
    db.commit()
    order = order_for(db, booking)
    settle(fake, order, gw_payment())

    report = pg.reconcile_before_expiry(db)

    assert report.accepted == [booking.id]
    assert [r.event_id for r in purchases(db)] == [f"purchase-{booking.public_token}"]


def test_coming_back_later_does_not_count_again(db: Session, fake, server_on: None) -> None:
    booking = website_booking(db)
    order = order_for(db, booking)
    settle(fake, order, gw_payment())
    pg.handle_webhook(
        db, account_key=ACCOUNT, raw_body=fire(fake, order, "success", gw_payment()), headers={}
    )

    pg.refresh_booking(db, booking.id)  # the status page check, days later

    assert len(purchases(db)) == 1
