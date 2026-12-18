"""utm_content and utm_term on a lead: captured, stored, shown in the lead detail.

Real PostgreSQL. The visitor's attribution goes in through the public step 1 and
enquiry endpoints, lands in the ``leads`` table, and comes back in
``attribution`` on ``GET /api/v1/admin/leads/{id}``. Leads that have no such
values (older leads, staff-created leads) must return ``null`` for both.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.lead import Lead
from tests.factories import make_location, make_user

pytestmark = pytest.mark.integration

_ORIGIN = {"Origin": "http://localhost:5173"}
PHONE = "9876543210"
OTHER_PHONE = "9123456780"
ATTRIBUTION = {
    "utm_source": "facebook",
    "utm_medium": "paid_social",
    "utm_campaign": "diwali_2026",
    "utm_content": "reel_birthday_a",
    "utm_term": "private theatre bangalore",
    "fbclid": "IwAR123",
    "landing_path": "/",
}


def _login_admin(client: TestClient, db: Session) -> None:
    admin = make_user(db, "admin")
    db.commit()
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": admin.username, "password": "pw-123456"},
        headers=_ORIGIN,
    )
    assert resp.status_code == 200, resp.text


def _step1(client: TestClient, location_id: int, **extra):
    body = {"location_id": location_id, "phone": PHONE, **extra}
    return client.post("/api/v1/public/leads", json=body, headers=_ORIGIN)


def _enquire(client: TestClient, location_id: int, **extra):
    body = {
        "source": "homepage_form",
        "location_id": location_id,
        "phone": OTHER_PHONE,
        "name": "Asha",
        **extra,
    }
    return client.post("/api/v1/public/enquiries", json=body, headers=_ORIGIN)


def _detail(client: TestClient, lead_id: int) -> dict:
    resp = client.get(f"/api/v1/admin/leads/{lead_id}", headers=_ORIGIN)
    assert resp.status_code == 200, resp.text
    return resp.json()["attribution"]


def _only_lead(db: Session) -> Lead:
    db.expire_all()
    return db.execute(select(Lead)).scalar_one()


# --- captured, stored, shown ---------------------------------------------------------
def test_step1_stores_utm_content_and_term_and_the_detail_shows_them(
    client: TestClient, db: Session
) -> None:
    loc = make_location(db)
    db.commit()

    resp = _step1(client, loc.id, attribution=ATTRIBUTION)

    assert resp.status_code == 201, resp.text
    lead = _only_lead(db)
    assert lead.utm_content == "reel_birthday_a"
    assert lead.utm_term == "private theatre bangalore"
    _login_admin(client, db)
    shown = _detail(client, lead.id)
    assert shown["utm_content"] == "reel_birthday_a"
    assert shown["utm_term"] == "private theatre bangalore"
    # The fields that were already shown are unchanged.
    assert shown["utm_source"] == "facebook"
    assert shown["utm_medium"] == "paid_social"
    assert shown["utm_campaign"] == "diwali_2026"
    assert shown["has_fbclid"] is True and shown["has_gclid"] is False


def test_an_enquiry_stores_utm_content_and_term_and_the_detail_shows_them(
    client: TestClient, db: Session
) -> None:
    loc = make_location(db)
    db.commit()

    resp = _enquire(client, loc.id, attribution=ATTRIBUTION)

    assert resp.status_code == 201, resp.text
    lead = _only_lead(db)
    assert (lead.utm_content, lead.utm_term) == ("reel_birthday_a", "private theatre bangalore")
    _login_admin(client, db)
    shown = _detail(client, lead.id)
    assert shown["utm_content"] == "reel_birthday_a"
    assert shown["utm_term"] == "private theatre bangalore"


def test_values_are_trimmed_before_they_are_stored(client: TestClient, db: Session) -> None:
    loc = make_location(db)
    db.commit()

    _step1(
        client,
        loc.id,
        attribution={"utm_source": "facebook", "utm_content": "  ad_7  ", "utm_term": " t "},
    )

    lead = _only_lead(db)
    assert (lead.utm_content, lead.utm_term) == ("ad_7", "t")


def test_only_utm_content_present_leaves_utm_term_null(
    client: TestClient, db: Session
) -> None:
    loc = make_location(db)
    db.commit()
    _step1(client, loc.id, attribution={"utm_source": "facebook", "utm_content": "ad_7"})
    lead = _only_lead(db)
    _login_admin(client, db)

    shown = _detail(client, lead.id)

    assert shown["utm_content"] == "ad_7"
    assert shown["utm_term"] is None


def test_the_first_attribution_is_kept_when_the_same_person_returns(
    client: TestClient, db: Session
) -> None:
    """Existing behaviour: a later visit does not overwrite the saved attribution."""
    loc = make_location(db)
    db.commit()
    first = _step1(client, loc.id, attribution=ATTRIBUTION)
    token = first.json()["lead_token"]

    _step1(
        client,
        loc.id,
        lead_token=token,
        attribution={"utm_source": "google", "utm_content": "other_ad", "utm_term": "other"},
    )

    lead = _only_lead(db)
    assert (lead.utm_content, lead.utm_term) == ("reel_birthday_a", "private theatre bangalore")


# --- leads with no such values keep working ------------------------------------------------
def test_a_lead_with_no_attribution_returns_null_not_an_error(
    client: TestClient, db: Session
) -> None:
    """Older leads and staff-created leads have NULL in every attribution column."""
    loc = make_location(db)
    lead = Lead(location_id=loc.id, phone=PHONE, source="whatsapp", channel="manual")
    db.add(lead)
    db.commit()
    _login_admin(client, db)

    shown = _detail(client, lead.id)

    assert shown["utm_content"] is None and shown["utm_term"] is None
    assert shown["utm_source"] is None and shown["landing_path"] is None
    assert shown["has_fbclid"] is False and shown["has_gclid"] is False


def test_a_lead_saved_before_these_fields_were_shown_still_loads(
    client: TestClient, db: Session
) -> None:
    """A lead with only the older attribution fields set has NULL for the new two."""
    loc = make_location(db)
    lead = Lead(
        location_id=loc.id,
        phone=PHONE,
        source="website",
        channel="meta_ads",
        utm_source="facebook",
        utm_campaign="diwali_2026",
        fbclid="IwAR1",
    )
    db.add(lead)
    db.commit()
    _login_admin(client, db)

    shown = _detail(client, lead.id)

    assert shown["utm_source"] == "facebook" and shown["utm_campaign"] == "diwali_2026"
    assert shown["utm_content"] is None and shown["utm_term"] is None


def test_the_lead_list_still_works_with_and_without_the_values(
    client: TestClient, db: Session
) -> None:
    loc = make_location(db)
    db.add_all(
        [
            Lead(location_id=loc.id, phone=PHONE, source="website", channel="meta_ads",
                 utm_content="ad_7", utm_term="t"),
            Lead(location_id=loc.id, phone=OTHER_PHONE, source="whatsapp", channel="manual"),
        ]
    )
    db.commit()
    _login_admin(client, db)

    resp = client.get("/api/v1/admin/leads", headers=_ORIGIN)

    assert resp.status_code == 200, resp.text
