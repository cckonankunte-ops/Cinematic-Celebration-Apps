"""Meta server events, part 2: admin settings, test connection and summary.

Covers part2-requirements R6 and the admin parts of R11: the token is never shown,
the server switch needs tracking on and a token, only admins may use any of it, and
Test connection returns safe text from a fake Meta client.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings
from app.integrations import meta_capi
from app.integrations.meta_capi import MetaResult
from app.models.meta_event import MetaEvent
from app.models.meta_settings import MetaSettings
from app.services import meta_tracking
from tests.factories import make_location, make_user

pytestmark = pytest.mark.integration

_ORIGIN = {"Origin": "http://localhost:5173"}
BASE = "/api/v1/admin/meta-tracking"
PIXEL = "1044754388639823"
TOKEN = "EAAtesttokenvalue1234567890abcdef"


def _login(client: TestClient, username: str) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "pw-123456"},
        headers=_ORIGIN,
    )
    assert resp.status_code == 200, resp.text


@pytest.fixture
def admin(client: TestClient, db: Session) -> None:
    user = make_user(db, "admin")
    db.commit()
    _login(client, user.username)


@pytest.fixture
def token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "META_CAPI_ACCESS_TOKEN", TOKEN)


class FakeClient:
    def __init__(self, result: MetaResult | Exception) -> None:
        self.result = result
        self.calls: list[str] = []

    def send_event(self, **_kwargs):  # pragma: no cover - never called here
        raise AssertionError("Test connection must not send an event")

    def check_connection(self, *, pixel_id: str) -> MetaResult:
        self.calls.append(pixel_id)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def meta(monkeypatch: pytest.MonkeyPatch):
    """Install a fake Meta client; returns a setter for its answer."""
    holder: dict[str, FakeClient] = {}

    def use(result: MetaResult | Exception) -> FakeClient:
        holder["client"] = FakeClient(result)
        return holder["client"]

    monkeypatch.setattr(meta_capi, "get_meta_client", lambda: holder["client"])
    return use


def _save(client: TestClient, **body):
    return client.patch(f"{BASE}/settings", json=body, headers=_ORIGIN)


def _tracking_on(client: TestClient) -> None:
    assert _save(client, pixel_id=PIXEL, enabled=True).status_code == 200


def _test(client: TestClient):
    return client.post(f"{BASE}/test-connection", headers=_ORIGIN)


# --- settings -------------------------------------------------------------------------
def test_the_settings_show_whether_a_token_is_set_but_never_the_token(
    client: TestClient, db: Session, admin: None, token: None
) -> None:
    body = client.get(f"{BASE}/settings").json()

    assert body["token_configured"] is True
    assert body["server_enabled"] is False and body["test_event_code"] is None
    assert TOKEN not in str(body)


def test_without_a_token_the_settings_say_so(
    client: TestClient, db: Session, admin: None
) -> None:
    assert client.get(f"{BASE}/settings").json()["token_configured"] is False


def test_server_events_switch_on_with_tracking_on_and_a_token(
    client: TestClient, db: Session, admin: None, token: None
) -> None:
    _tracking_on(client)

    resp = _save(client, server_enabled=True)

    assert resp.status_code == 200 and resp.json()["server_enabled"] is True
    assert TOKEN not in resp.text
    db.expire_all()
    assert db.get(MetaSettings, 1).server_enabled is True


def test_server_events_need_a_token(client: TestClient, db: Session, admin: None) -> None:
    _tracking_on(client)

    resp = _save(client, server_enabled=True)

    assert resp.status_code == 422
    assert "META_CAPI_ACCESS_TOKEN" in resp.json()["error"]["message"]
    assert client.get(f"{BASE}/settings").json()["server_enabled"] is False


def test_server_events_need_tracking_on(
    client: TestClient, db: Session, admin: None, token: None
) -> None:
    assert _save(client, pixel_id=PIXEL).status_code == 200  # saved, tracking off

    assert _save(client, server_enabled=True).status_code == 422


def test_turning_tracking_off_turns_server_events_off(
    client: TestClient, db: Session, admin: None, token: None
) -> None:
    _tracking_on(client)
    _save(client, server_enabled=True)

    body = _save(client, enabled=False).json()

    assert body["server_enabled"] is False


def test_the_test_event_code_is_saved_trimmed_and_cleared(
    client: TestClient, db: Session, admin: None
) -> None:
    assert _save(client, test_event_code="  TEST12345 ").json()["test_event_code"] == "TEST12345"
    assert _save(client, test_event_code="").json()["test_event_code"] is None


@pytest.mark.parametrize("bad", ["TEST 123", "x" * 65, "<script>"])
def test_a_bad_test_event_code_is_refused(
    client: TestClient, db: Session, admin: None, bad: str
) -> None:
    assert _save(client, test_event_code=bad).status_code == 422


def test_a_token_cannot_be_sent_to_the_api(
    client: TestClient, db: Session, admin: None
) -> None:
    assert _save(client, access_token=TOKEN).status_code == 422


# --- test connection ---------------------------------------------------------------------
def test_test_connection_reports_the_dataset_name(
    client: TestClient, db: Session, admin: None, token: None, meta
) -> None:
    _tracking_on(client)
    fake = meta(MetaResult("sent", 200, f'{{"id":"{PIXEL}","name":"Cinematic Pixel"}}'))

    body = _test(client).json()

    assert body == {"ok": True, "message": "Connected to Cinematic Pixel."}
    assert fake.calls == [PIXEL]


def test_test_connection_without_a_token_does_not_call_meta(
    client: TestClient, db: Session, admin: None, meta
) -> None:
    _tracking_on(client)
    fake = meta(MetaResult("sent", 200, "{}"))

    body = _test(client).json()

    assert body["ok"] is False and ".env" in body["message"]
    assert fake.calls == []


def test_test_connection_without_a_pixel_id_does_not_call_meta(
    client: TestClient, db: Session, admin: None, token: None, meta
) -> None:
    fake = meta(MetaResult("sent", 200, "{}"))

    body = _test(client).json()

    assert body["ok"] is False and "Pixel ID" in body["message"]
    assert fake.calls == []


def test_a_refusal_from_meta_is_shown_without_the_token(
    client: TestClient, db: Session, admin: None, token: None, meta
) -> None:
    _tracking_on(client)
    body_text = (
        '{"error":{"message":"Invalid OAuth access token '
        + TOKEN
        + ' for 9876543210","code":190}}'
    )
    meta(MetaResult("failed", 400, body_text))

    body = _test(client).json()

    assert body["ok"] is False
    assert body["message"].startswith("Meta refused the request (HTTP 400): Invalid OAuth")
    assert TOKEN not in body["message"] and "9876543210" not in body["message"]


def test_an_answer_for_another_pixel_is_not_ok(
    client: TestClient, db: Session, admin: None, token: None, meta
) -> None:
    _tracking_on(client)
    meta(MetaResult("sent", 200, '{"id":"111","name":"Someone else"}'))

    assert _test(client).json()["ok"] is False


@pytest.mark.parametrize(
    "result", [MetaResult("retry", None, "ConnectTimeout"), RuntimeError("boom")]
)
def test_meta_unreachable_is_a_safe_message_not_an_error(
    client: TestClient, db: Session, admin: None, token: None, meta, result
) -> None:
    _tracking_on(client)
    meta(result)

    resp = _test(client)

    assert resp.status_code == 200
    assert resp.json() == {**resp.json(), "ok": False}
    assert "reach Meta" in resp.json()["message"]


# --- summary ----------------------------------------------------------------------------
def _event(db: Session, n: int, **kwargs) -> MetaEvent:
    values = {
        "event_name": "Lead",
        "event_id": f"lead-{n}",
        "payload": {},
        "event_time": datetime.now(UTC),
        **kwargs,
    }
    row = MetaEvent(**values)
    db.add(row)
    return row


def test_the_summary_counts_the_last_seven_days(
    client: TestClient, db: Session, admin: None
) -> None:
    now = datetime.now(UTC)
    sent_at = now - timedelta(hours=1)
    _event(db, 1, status="sent", sent_at=sent_at)
    _event(db, 2, status="sent", sent_at=now - timedelta(hours=3))
    _event(db, 3)  # pending
    _event(db, 4, status="sending", claimed_at=now)
    _event(db, 5, status="failed", last_error="x")
    _event(db, 6, status="sent", sent_at=now, created_at=now - timedelta(days=8))  # too old
    db.commit()

    body = client.get(f"{BASE}/summary").json()

    assert (body["sent"], body["waiting"], body["failed"]) == (2, 2, 1)
    assert datetime.fromisoformat(body["last_sent_at"]) == sent_at
    assert body["last_failed_at"] is not None


def test_an_empty_summary(client: TestClient, db: Session, admin: None) -> None:
    assert client.get(f"{BASE}/summary").json() == {
        "sent": 0,
        "waiting": 0,
        "failed": 0,
        "last_sent_at": None,
        "last_failed_at": None,
    }


def test_the_summary_service_uses_the_given_time(db: Session) -> None:
    now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    _event(db, 1, status="sent", sent_at=now, created_at=now - timedelta(days=6))
    db.commit()

    assert meta_tracking.event_summary(db, now=now).sent == 1
    assert meta_tracking.event_summary(db, now=now + timedelta(days=2)).sent == 0


# --- who may use it ------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["staff", "receptionist"])
def test_only_admins_may_test_or_see_the_summary(
    client: TestClient, db: Session, role: str, token: None, meta
) -> None:
    loc = make_location(db)
    user = make_user(db, role, location_id=loc.id)
    db.commit()
    _login(client, user.username)
    fake = meta(MetaResult("sent", 200, "{}"))

    assert _test(client).status_code == 403
    assert client.get(f"{BASE}/summary").status_code == 403
    assert _save(client, server_enabled=True).status_code == 403
    assert fake.calls == []


def test_a_visitor_cannot_test_or_see_the_summary(client: TestClient) -> None:
    assert _test(client).status_code == 401
    assert client.get(f"{BASE}/summary").status_code == 401
