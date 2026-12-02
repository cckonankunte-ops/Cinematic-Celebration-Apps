"""Customer online-payment flow over HTTP (real PostgreSQL, fake gateway).

Spec cashfree-payments, tasks 7 and 8: booking creation chooses online or manual
payment, the status page reports payment state, /pay resumes or retries, and the
webhook endpoint answers the gateway.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.payment_config import load_payment_config
from app.integrations.payments import GatewayPayment, OrderStatus, WebhookEvent
from app.models.booking import Booking
from app.models.payment import Payment
from app.models.payment_order import PaymentOrder
from app.routers.webhooks import gateway as webhook_router
from app.services import booking as booking_service
from app.services import payment_gateway as pg
from tests.factories import future_date, make_location, make_plan, make_slot
from tests.integration.test_payment_gateway import ACCOUNT, FakeProvider, gw_payment

pytestmark = pytest.mark.integration

_ORIGIN = {"Origin": "http://localhost:5173"}


def _config(branch_slug: str | None = None):
    env = {
        f"PAYMENT_ACCOUNT_{ACCOUNT.upper()}_PROVIDER": "cashfree",
        f"PAYMENT_ACCOUNT_{ACCOUNT.upper()}_ENV": "sandbox",
        f"PAYMENT_ACCOUNT_{ACCOUNT.upper()}_APP_ID": "app",
        f"PAYMENT_ACCOUNT_{ACCOUNT.upper()}_SECRET_KEY": "secret",
    }
    if branch_slug:
        env["PAYMENT_BRANCH_ACCOUNTS"] = f"{branch_slug}:{ACCOUNT}"
    else:
        env["PAYMENT_DEFAULT_ACCOUNT"] = ACCOUNT
    return load_payment_config(env)


@pytest.fixture
def online(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    provider = FakeProvider()
    config = _config()
    for module in (pg, booking_service, webhook_router):
        monkeypatch.setattr(module, "get_payment_config", lambda: config)
    monkeypatch.setattr(pg, "get_payment_provider", lambda *a, **k: provider)
    monkeypatch.setattr(settings, "PUBLIC_SITE_URL", "https://site.example.com")
    monkeypatch.setattr(settings, "PUBLIC_API_URL", "https://api.example.com")
    return provider


def _seed(db: Session, *, advance_paise: int = 50000) -> tuple[int, int, int]:
    loc = make_location(db)
    plan = make_plan(db, loc.id, max_people_allowed=10, advance_paise=advance_paise)
    slot = make_slot(db, plan.id)
    db.commit()
    return loc.id, plan.id, slot.id


def _payload(loc_id: int, plan_id: int, slot_id: int) -> dict:
    return {
        "location_id": loc_id,
        "plan_id": plan_id,
        "slot_id": slot_id,
        "booking_date": future_date().isoformat(),
        "booking_name": "Priya S",
        "phone": "9876543210",
        "people": 4,
        "special_decor": [],
        "combos": [],
    }


def _book(client: TestClient, db: Session, **seed_kwargs):
    ids = _seed(db, **seed_kwargs)
    resp = client.post("/api/v1/public/bookings", json=_payload(*ids), headers=_ORIGIN)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _the_booking(db: Session) -> Booking:
    db.expire_all()
    return db.execute(select(Booking)).scalar_one()


# --- creating a booking ---------------------------------------------------------------
def test_a_branch_with_a_gateway_starts_online_payment(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    body = _book(client, db, advance_paise=70000)

    assert body["payment_mode"] == "gateway"
    assert body["payment_session_id"] == "session_x"
    assert body["gateway_mode"] == "sandbox"
    assert body["online_amount_paise"] == 70000 == body["advance_paise"]
    assert body["payment_instructions"] == ""
    booking = _the_booking(db)
    assert booking.payment_mode == "gateway" and booking.status == "pending"
    assert booking.hold_expires_at is not None
    assert db.query(PaymentOrder).count() == 1


def test_the_online_amount_has_a_500_rupee_floor(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    body = _book(client, db, advance_paise=10000)
    assert body["online_amount_paise"] == 50000


def test_the_client_cannot_choose_the_amount(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    ids = _seed(db)
    payload = _payload(*ids) | {"advance_paise": 1, "total_paise": 1}
    resp = client.post("/api/v1/public/bookings", json=payload, headers=_ORIGIN)
    assert resp.status_code == 201
    assert resp.json()["online_amount_paise"] == 50000


def test_a_gateway_outage_falls_back_to_manual_payment(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    online.down = True

    body = _book(client, db, advance_paise=70000)

    assert body["payment_mode"] == "manual" and body["gateway_unavailable"] is True
    assert body["payment_instructions"] != ""
    assert body["payment_session_id"] is None
    booking = _the_booking(db)
    assert booking.payment_mode == "manual" and booking.hold_expires_at is None
    assert booking.advance_paise == 70000  # the branch advance, not the online amount
    assert booking.status == "pending"
    assert db.query(PaymentOrder).count() == 0


def test_without_a_gateway_everything_stays_manual(client: TestClient, db: Session) -> None:
    body = _book(client, db)
    assert body["payment_mode"] == "manual" and body["gateway_unavailable"] is False
    assert body["payment_instructions"] != ""
    assert _the_booking(db).hold_expires_at is None


def test_only_mapped_branches_pay_online(
    client: TestClient, db: Session, online: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(branch_slug="some-other-branch")
    for module in (pg, booking_service, webhook_router):
        monkeypatch.setattr(module, "get_payment_config", lambda: config)

    body = _book(client, db)

    assert body["payment_mode"] == "manual"


# --- status page ----------------------------------------------------------------------
def _status(client: TestClient, token: str, **params):
    return client.get(f"/api/v1/public/bookings/{token}", params=params)


def test_status_of_an_unpaid_online_booking(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    body = _status(client, token).json()
    assert body["payment_mode"] == "gateway" and body["payment_state"] == "awaiting"
    assert body["can_retry"] is True and body["hold_expires_at"] is not None


def test_returning_from_checkout_accepts_a_paid_booking(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    order = db.execute(select(PaymentOrder)).scalar_one()
    online.orders[order.provider_order_id] = OrderStatus(
        order.provider_order_id, "paid", (gw_payment(),)
    )

    plain = _status(client, token).json()  # no refresh: no gateway call
    assert plain["status"] == "pending"

    body = _status(client, token, refresh="true").json()
    assert body["status"] == "accepted" and body["payment_state"] == "paid"
    assert db.query(Payment).count() == 1


def test_refresh_survives_a_gateway_outage(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    online.down = True
    resp = _status(client, token, refresh="true")
    assert resp.status_code == 200 and resp.json()["status"] == "pending"


def test_a_failed_attempt_shows_failed_and_can_be_retried(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    order = db.execute(select(PaymentOrder)).scalar_one()
    order.status = "failed"
    db.commit()

    body = _status(client, token).json()
    assert body["payment_state"] == "failed" and body["can_retry"] is True

    pay = client.post(f"/api/v1/public/bookings/{token}/pay")
    assert pay.status_code == 200
    assert db.query(PaymentOrder).count() == 2


def test_pay_resumes_the_open_order(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    pay = client.post(f"/api/v1/public/bookings/{token}/pay")
    assert pay.status_code == 200
    assert pay.json()["payment_session_id"] == "session_x"
    assert db.query(PaymentOrder).count() == 1


def test_pay_is_refused_after_the_hold_ends(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    booking = _the_booking(db)
    booking.hold_expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    assert client.post(f"/api/v1/public/bookings/{token}/pay").status_code == 422


def test_pay_for_an_unknown_token_is_404(client: TestClient, online: FakeProvider) -> None:
    assert client.post("/api/v1/public/bookings/nope/pay").status_code == 404


def test_a_manual_booking_status_has_no_online_state(client: TestClient, db: Session) -> None:
    token = _book(client, db)["booking_token"]
    body = _status(client, token).json()
    assert body["payment_mode"] == "manual" and body["payment_state"] == "none"
    assert body["can_retry"] is False


# --- webhook endpoint -------------------------------------------------------------------
def _hook(client: TestClient, account: str = ACCOUNT, provider: str = "cashfree"):
    return client.post(f"/api/v1/webhooks/{provider}/{account}", content=b"{}")


def test_a_webhook_for_an_unknown_account_is_404(client: TestClient, online: FakeProvider) -> None:
    assert _hook(client, account="ghost").status_code == 404
    assert _hook(client, provider="other").status_code == 404
    assert _hook(client, account="manual").status_code == 404


def test_a_bad_signature_is_401(client: TestClient, online: FakeProvider) -> None:
    online.bad_signature = True
    assert _hook(client).status_code == 401


def test_a_valid_webhook_accepts_the_booking_once(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    order = db.execute(select(PaymentOrder)).scalar_one()
    payment = gw_payment()
    online.orders[order.provider_order_id] = OrderStatus(
        order.provider_order_id, "paid", (payment,)
    )
    online.event = WebhookEvent(
        event_key="PAYMENT_SUCCESS_WEBHOOK:p1:SUCCESS",
        kind="success",
        provider_order_id=order.provider_order_id,
        payment=payment,
    )

    first = _hook(client)
    second = _hook(client)

    assert first.status_code == 200 and first.json()["outcome"] == "accepted"
    assert second.status_code == 200 and second.json()["outcome"] == "duplicate"
    assert _status(client, token).json()["status"] == "accepted"
    assert db.query(Payment).count() == 1


def test_an_unconfirmed_success_is_503_so_the_gateway_retries(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    _book(client, db)
    order = db.execute(select(PaymentOrder)).scalar_one()
    online.event = WebhookEvent(
        event_key="PAYMENT_SUCCESS_WEBHOOK:p9:SUCCESS",
        kind="success",
        provider_order_id=order.provider_order_id,
        payment=GatewayPayment("p9", "success", 50000, "INR", "upi"),
    )
    assert _hook(client).status_code == 503
    assert db.query(Payment).count() == 0


def test_an_oversized_webhook_is_rejected(client: TestClient, online: FakeProvider) -> None:
    resp = client.post(f"/api/v1/webhooks/cashfree/{ACCOUNT}", content=b"x" * 70_000)
    assert resp.status_code == 400


# --- "confirming" only when a payment is really under way ---------------------------------
def test_an_open_order_with_no_attempt_is_not_in_progress(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    """The customer opened the payment page and went Back: still just awaiting."""
    token = _book(client, db)["booking_token"]
    body = _status(client, token, refresh="true").json()
    assert body["payment_state"] == "awaiting"
    assert body["payment_in_progress"] is False
    assert body["can_retry"] is True


def test_a_pending_attempt_is_reported_as_in_progress(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    order = db.execute(select(PaymentOrder)).scalar_one()
    online.orders[order.provider_order_id] = OrderStatus(
        order.provider_order_id, "active", (gw_payment(status="pending"),)
    )

    body = _status(client, token, refresh="true").json()

    assert body["payment_in_progress"] is True
    assert body["status"] == "pending"
    # Without a refresh the page makes no gateway call, so it cannot know.
    assert _status(client, token).json()["payment_in_progress"] is False


# --- giving up a held booking, and replacing it with a new one --------------------------------
def _post_booking(client: TestClient, ids: tuple[int, int, int], **extra):
    return client.post(
        "/api/v1/public/bookings", json={**_payload(*ids), **extra}, headers=_ORIGIN
    )


def _next_day() -> str:
    return (future_date() + timedelta(days=1)).isoformat()


def _by_token(db: Session, token: str) -> Booking:
    db.expire_all()
    return db.execute(select(Booking).where(Booking.public_token == token)).scalar_one()


def _cancel(client: TestClient, token: str):
    return client.post(f"/api/v1/public/bookings/{token}/cancel")


def test_cancelling_frees_the_slot_for_a_new_booking(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    ids = _seed(db)
    first = _post_booking(client, ids).json()["booking_token"]
    assert _post_booking(client, ids).status_code == 409  # their own hold blocks it

    resp = _cancel(client, first)

    assert resp.status_code == 200 and resp.json()["outcome"] == "released"
    assert _by_token(db, first).status == "cancelled"
    assert _post_booking(client, ids).status_code == 201
    assert _cancel(client, first).json()["outcome"] == "already_released"


def test_cancelling_is_refused_while_a_payment_is_under_way(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    order = db.execute(select(PaymentOrder)).scalar_one()
    online.orders[order.provider_order_id] = OrderStatus(
        order.provider_order_id, "active", (gw_payment(status="pending"),)
    )

    resp = _cancel(client, token)

    assert resp.json()["outcome"] == "in_progress"
    assert _by_token(db, token).status == "pending"


def test_cancelling_a_paid_booking_confirms_it_instead(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    order = db.execute(select(PaymentOrder)).scalar_one()
    online.orders[order.provider_order_id] = OrderStatus(
        order.provider_order_id, "paid", (gw_payment(),)
    )

    resp = _cancel(client, token)

    assert resp.json()["outcome"] == "paid"
    assert _by_token(db, token).status == "accepted"
    assert db.query(Payment).count() == 1


def test_cancelling_when_the_gateway_is_down_changes_nothing(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    token = _book(client, db)["booking_token"]
    online.down = True

    resp = _cancel(client, token)

    assert resp.status_code == 503
    assert _by_token(db, token).status == "pending"


def test_cancelling_an_unknown_booking_is_404(client: TestClient, online: FakeProvider) -> None:
    assert _cancel(client, "nope").status_code == 404


def test_a_manual_booking_cannot_be_cancelled_online(client: TestClient, db: Session) -> None:
    token = _book(client, db)["booking_token"]
    assert _cancel(client, token).json()["outcome"] == "not_online"
    assert _by_token(db, token).status == "pending"


def test_a_new_booking_replaces_the_old_hold_on_the_same_slot(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    ids = _seed(db)
    first = _post_booking(client, ids).json()["booking_token"]

    resp = _post_booking(client, ids, replaces_token=first)

    assert resp.status_code == 201 and resp.json()["payment_mode"] == "gateway"
    assert _by_token(db, first).status == "cancelled"
    assert _by_token(db, resp.json()["booking_token"]).status == "pending"


def test_a_new_booking_for_another_day_also_gives_up_the_old_hold(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    ids = _seed(db)
    first = _post_booking(client, ids).json()["booking_token"]

    resp = _post_booking(client, ids, replaces_token=first, booking_date=_next_day())

    assert resp.status_code == 201
    assert _by_token(db, first).status == "cancelled"


def test_without_the_token_the_old_hold_stays(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    ids = _seed(db)
    first = _post_booking(client, ids).json()["booking_token"]

    resp = _post_booking(client, ids, booking_date=_next_day())

    assert resp.status_code == 201
    assert _by_token(db, first).status == "pending"


def test_a_made_up_token_is_ignored(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    ids = _seed(db)
    assert _post_booking(client, ids, replaces_token="made-up").status_code == 201


def test_a_hold_with_a_payment_under_way_is_not_replaced(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    ids = _seed(db)
    first = _post_booking(client, ids).json()["booking_token"]
    order = db.execute(select(PaymentOrder)).scalar_one()
    online.orders[order.provider_order_id] = OrderStatus(
        order.provider_order_id, "active", (gw_payment(status="pending"),)
    )

    same_slot = _post_booking(client, ids, replaces_token=first)
    other_day = _post_booking(client, ids, replaces_token=first, booking_date=_next_day())

    assert same_slot.status_code == 409
    assert other_day.status_code == 201
    assert _by_token(db, first).status == "pending"


def test_a_gateway_outage_leaves_the_old_hold_alone(
    client: TestClient, db: Session, online: FakeProvider
) -> None:
    ids = _seed(db)
    first = _post_booking(client, ids).json()["booking_token"]
    online.down = True

    resp = _post_booking(client, ids, replaces_token=first, booking_date=_next_day())

    assert resp.status_code == 201  # the new booking is never blocked by it
    assert _by_token(db, first).status == "pending"
