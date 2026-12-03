"""Meta ads tracking, part 1: settings and the public pixel config (real PostgreSQL).

The public config must reveal only "on or off" and the public Pixel ID. Only admins
may read or change the settings. Tracking cannot be switched on without a Pixel ID.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.meta_settings import MetaSettings
from tests.factories import make_location, make_user

pytestmark = pytest.mark.integration

_ORIGIN = {"Origin": "http://localhost:5173"}
SETTINGS = "/api/v1/admin/meta-tracking/settings"
CONFIG = "/api/v1/public/meta-tracking/config"
PIXEL = "123456789012345"


def _login(client: TestClient, username: str) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "pw-123456"},
        headers=_ORIGIN,
    )
    assert resp.status_code == 200, resp.text


def _as_admin(client: TestClient, db: Session) -> None:
    admin = make_user(db, "admin")
    db.commit()
    _login(client, admin.username)


def _save(client: TestClient, **body):
    return client.patch(SETTINGS, json=body, headers=_ORIGIN)


# --- public config ------------------------------------------------------------------
def test_with_no_settings_tracking_is_off(client: TestClient) -> None:
    resp = client.get(CONFIG)
    assert resp.status_code == 200
    assert resp.json() == {"enabled": False, "pixel_id": None}


def test_the_public_config_is_cacheable_for_at_most_a_minute(client: TestClient) -> None:
    assert client.get(CONFIG).headers["cache-control"] == "public, max-age=60"


def test_public_config_needs_no_login_and_reveals_only_two_fields(
    client: TestClient, db: Session
) -> None:
    _as_admin(client, db)
    assert _save(client, pixel_id=PIXEL, enabled=True).status_code == 200
    client.cookies.clear()  # a visitor, not logged in

    body = client.get(CONFIG).json()

    assert body == {"enabled": True, "pixel_id": PIXEL}


def test_a_saved_pixel_id_stays_hidden_while_tracking_is_off(
    client: TestClient, db: Session
) -> None:
    _as_admin(client, db)
    assert _save(client, pixel_id=PIXEL).status_code == 200  # saved, still off
    client.cookies.clear()

    assert client.get(CONFIG).json() == {"enabled": False, "pixel_id": None}


# --- admin settings --------------------------------------------------------------------
def test_an_admin_can_read_the_default_settings(client: TestClient, db: Session) -> None:
    _as_admin(client, db)
    body = client.get(SETTINGS).json()
    assert body["enabled"] is False and body["pixel_id"] is None


def test_an_admin_turns_tracking_on_with_a_pixel_id(client: TestClient, db: Session) -> None:
    _as_admin(client, db)

    resp = _save(client, pixel_id=PIXEL, enabled=True)

    assert resp.status_code == 200
    body = resp.json()
    assert (body["enabled"], body["pixel_id"]) == (True, PIXEL)
    assert client.get(SETTINGS).json()["pixel_id"] == PIXEL
    assert db.get(MetaSettings, 1).updated_by_user_id is not None


def test_tracking_cannot_be_turned_on_without_a_pixel_id(
    client: TestClient, db: Session
) -> None:
    _as_admin(client, db)

    resp = _save(client, enabled=True)

    assert resp.status_code == 422
    assert client.get(SETTINGS).json()["enabled"] is False


def test_clearing_the_pixel_id_while_on_is_refused(client: TestClient, db: Session) -> None:
    _as_admin(client, db)
    _save(client, pixel_id=PIXEL, enabled=True)

    resp = _save(client, pixel_id="")

    assert resp.status_code == 422
    assert client.get(SETTINGS).json()["pixel_id"] == PIXEL


def test_switching_off_keeps_the_pixel_id(client: TestClient, db: Session) -> None:
    _as_admin(client, db)
    _save(client, pixel_id=PIXEL, enabled=True)

    resp = _save(client, enabled=False)

    assert resp.json() == {**resp.json(), "enabled": False, "pixel_id": PIXEL}
    client.cookies.clear()
    assert client.get(CONFIG).json() == {"enabled": False, "pixel_id": None}


@pytest.mark.parametrize("bad", ["12ab34", "1234 5678", "pixel", "١٢٣٤", "1" * 33])
def test_a_pixel_id_must_be_digits(client: TestClient, db: Session, bad: str) -> None:
    _as_admin(client, db)
    assert _save(client, pixel_id=bad).status_code == 422


def test_spaces_around_a_pixel_id_are_trimmed(client: TestClient, db: Session) -> None:
    _as_admin(client, db)
    assert _save(client, pixel_id=f"  {PIXEL}  ").json()["pixel_id"] == PIXEL


def test_leaving_a_field_out_keeps_its_value(client: TestClient, db: Session) -> None:
    _as_admin(client, db)
    _save(client, pixel_id=PIXEL, enabled=True)

    body = _save(client, enabled=True).json()

    assert body["pixel_id"] == PIXEL


# --- who may use it ------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["staff", "receptionist"])
def test_only_admins_may_use_the_settings(client: TestClient, db: Session, role: str) -> None:
    loc = make_location(db)
    user = make_user(db, role, location_id=loc.id)
    db.commit()
    _login(client, user.username)

    assert client.get(SETTINGS).status_code == 403
    assert _save(client, pixel_id=PIXEL).status_code == 403
    assert client.get(CONFIG).json()["enabled"] is False  # nothing was saved


def test_a_visitor_cannot_use_the_settings(client: TestClient) -> None:
    assert client.get(SETTINGS).status_code == 401
    assert _save(client, pixel_id=PIXEL).status_code == 401


# --- database rules ---------------------------------------------------------------------------
def test_the_table_holds_one_row_only(db: Session) -> None:
    db.add(MetaSettings(id=2, enabled=False))
    with pytest.raises(IntegrityError):
        db.commit()


def test_the_database_refuses_a_non_numeric_pixel_id(db: Session) -> None:
    db.add(MetaSettings(id=1, enabled=False, pixel_id="abc"))
    with pytest.raises(IntegrityError):
        db.commit()


def test_the_migration_follows_the_cashfree_migration() -> None:
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "0029_create_meta_settings.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0029", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (module.revision, module.down_revision) == ("0029", "0028")
