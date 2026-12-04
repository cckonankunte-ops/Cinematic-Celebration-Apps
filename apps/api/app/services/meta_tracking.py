"""Meta ads tracking: settings (part 1) and server events (part 2).

Business rules:

* No settings row means tracking is off.
* Tracking can only be switched on while a Pixel ID is saved.
* The public config tells the site to load the pixel only when it is on and has a
  Pixel ID. It never returns anything else.
* Server events need tracking on, a Pixel ID, the server switch on and the access
  token in the environment. Business code only queues rows here; the delivery job
  sends them.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import settings as app_settings
from app.core.errors import ValidationFailedError
from app.core.logging import get_logger
from app.integrations import meta_capi
from app.models.booking import Booking
from app.models.lead import Lead
from app.models.meta_event import MetaContext, MetaEvent
from app.models.meta_settings import MetaSettings
from app.models.payment import Payment
from app.models.plan import Plan
from app.schemas.meta_tracking import (
    MetaConnectionResult,
    MetaEventSummary,
    MetaIn,
    MetaPublicConfig,
    MetaSettingsRead,
    MetaSettingsUpdate,
)
from app.services.meta_payload import (
    EVENT_LEAD,
    EVENT_PURCHASE,
    PayloadInput,
    build_event,
    safe_text,
    strip_query,
)

log = get_logger("app.services.meta_tracking")

SETTINGS_ID = 1


def _row(db: Session) -> MetaSettings | None:
    return db.get(MetaSettings, SETTINGS_ID)


def token_configured() -> bool:
    """Whether the server has the Conversions API token (never its value)."""
    return bool(app_settings.META_CAPI_ACCESS_TOKEN)


def to_read(row: MetaSettings | None) -> MetaSettingsRead:
    if row is None:
        return MetaSettingsRead(
            enabled=False, pixel_id=None, token_configured=token_configured(), updated_at=None
        )
    return MetaSettingsRead(
        enabled=row.enabled,
        pixel_id=row.pixel_id,
        server_enabled=row.server_enabled,
        test_event_code=row.test_event_code,
        token_configured=token_configured(),
        updated_at=row.updated_at,
    )


def get_settings(db: Session) -> MetaSettingsRead:
    return to_read(_row(db))


def update_settings(db: Session, body: MetaSettingsUpdate, *, user_id: int) -> MetaSettingsRead:
    """Apply a partial update and commit.

    Tracking needs a Pixel ID. Server events also need tracking on and the token
    in the server environment. Switching tracking off also switches server events
    off, so nothing is sent while tracking is off.
    """
    row = _row(db)
    enabled = row.enabled if row is not None else False
    pixel_id = row.pixel_id if row is not None else None
    server_enabled = row.server_enabled if row is not None else False
    test_event_code = row.test_event_code if row is not None else None

    if body.enabled is not None:
        enabled = body.enabled
    if body.pixel_id is not None:
        pixel_id = body.pixel_id or None  # empty string clears it
    if body.server_enabled is not None:
        server_enabled = body.server_enabled
    if body.test_event_code is not None:
        test_event_code = body.test_event_code or None  # empty string clears it

    if enabled and not pixel_id:
        raise ValidationFailedError("Add the Pixel ID before turning tracking on.")
    if body.server_enabled and not enabled:
        raise ValidationFailedError("Turn tracking on before turning server events on.")
    if body.server_enabled and not token_configured():
        raise ValidationFailedError(
            "Add META_CAPI_ACCESS_TOKEN to the server .env and restart the API first."
        )
    if not enabled:
        server_enabled = False

    if row is None:
        row = MetaSettings(id=SETTINGS_ID)
        db.add(row)
    row.enabled = enabled
    row.pixel_id = pixel_id
    row.server_enabled = server_enabled
    row.test_event_code = test_event_code
    row.updated_by_user_id = user_id
    db.commit()
    db.refresh(row)
    return to_read(row)


def public_config(db: Session) -> MetaPublicConfig:
    """What the customer site may know: on or off, and the public Pixel ID."""
    row = _row(db)
    if row is None or not row.enabled or not row.pixel_id:
        return MetaPublicConfig(enabled=False, pixel_id=None)
    return MetaPublicConfig(enabled=True, pixel_id=row.pixel_id)


# =====================================================================================
# Part 2: server events (Conversions API). Business code calls these inside its own
# transaction; they only insert rows (the delivery job sends them). Every call is
# fail-open: an error rolls back its own savepoint, is logged with an error code,
# and the booking, enquiry, payment or webhook carries on unchanged.
# =====================================================================================


@dataclass(frozen=True)
class RequestContext:
    """Who made the request, as seen by the API through Caddy."""

    client_ip: str | None = None
    user_agent: str | None = None


def server_events_active(db: Session) -> bool:
    """True only when everything needed to send server events is in place."""
    row = _row(db)
    return bool(
        row is not None
        and row.enabled
        and row.server_enabled
        and row.pixel_id
        and app_settings.META_CAPI_ACCESS_TOKEN
    )


@contextmanager
def _fail_open(code: str, **ids: object) -> Iterator[None]:
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - tracking must never break business code
        log.error("meta_emit_failed", code=code, error=type(exc).__name__, **ids)


def new_lead_event_id() -> str:
    return f"lead-{secrets.token_hex(16)}"


def booking_purchase_event_id(booking: Booking) -> str:
    """One Purchase per booking; the browser uses this same id."""
    return f"purchase-{booking.public_token}"


def assign_lead_event_id(db: Session, lead: Lead) -> str:
    """The lead's one Lead id, created the first time and never changed.

    Not gated by the tracking switch: the browser pixel needs the id even when
    server events are off. The id is random and holds no personal data.
    """
    if not lead.meta_lead_event_id:
        lead.meta_lead_event_id = new_lead_event_id()
        db.flush()
    return lead.meta_lead_event_id


def _save_context(
    db: Session,
    *,
    lead_id: int | None = None,
    booking_id: int | None = None,
    meta: MetaIn | None,
    request: RequestContext | None,
) -> MetaContext:
    """Create the lead's or booking's context once; later calls only fill gaps."""
    column = MetaContext.lead_id if lead_id is not None else MetaContext.booking_id
    owner = lead_id if lead_id is not None else booking_id
    ctx = db.execute(select(MetaContext).where(column == owner)).scalar_one_or_none()
    if ctx is None:
        ctx = MetaContext(lead_id=lead_id, booking_id=booking_id)
        db.add(ctx)
    if meta is not None:
        ctx.fbp = ctx.fbp or meta.fbp
        ctx.fbc = ctx.fbc or meta.fbc
        ctx.source_url = ctx.source_url or strip_query(meta.source_url)
    if request is not None:
        ctx.client_ip = ctx.client_ip or (request.client_ip or None)
        ctx.user_agent = ctx.user_agent or ((request.user_agent or "")[:500] or None)
    db.flush()
    return ctx


def _plan_title(db: Session, plan_id: int | None) -> str | None:
    if plan_id is None:
        return None
    plan = db.get(Plan, plan_id)
    return plan.title if plan is not None else None


def _queue(
    db: Session,
    *,
    payload_input: PayloadInput,
    lead_id: int | None = None,
    booking_id: int | None = None,
    payment_id: int | None = None,
) -> None:
    """Insert one outbox row; an existing (event_name, event_id) makes it a no-op."""
    payload = build_event(payload_input)
    db.execute(
        pg_insert(MetaEvent)
        .values(
            event_name=payload_input.event_name,
            event_id=payload_input.event_id,
            lead_id=lead_id,
            booking_id=booking_id,
            payment_id=payment_id,
            status="pending",
            payload=payload,
            event_time=payload_input.event_time,
        )
        .on_conflict_do_nothing(constraint="uq_meta_events_name_event_id")
    )


def _lead_payload(
    lead: Lead, ctx: MetaContext | None, *, event_id: str, email: str | None, plan: str | None
) -> PayloadInput:
    return PayloadInput(
        event_name=EVENT_LEAD,
        event_id=event_id,
        event_time=lead.created_at,
        phone=lead.phone,
        email=email,
        client_ip=ctx.client_ip if ctx else None,
        user_agent=ctx.user_agent if ctx else None,
        fbp=ctx.fbp if ctx else None,
        fbc=ctx.fbc if ctx else None,
        fbclid=lead.fbclid,
        fbclid_seen_at=lead.landed_at,
        source_url=ctx.source_url if ctx else None,
        content_name=plan,
    )


def track_website_lead(
    db: Session,
    lead: Lead,
    *,
    meta: MetaIn | None,
    request: RequestContext | None,
    email: str | None = None,
    queue_event: bool = True,
) -> str | None:
    """A lead from the website (step 1 or an enquiry form). Returns its Lead id.

    The id is always assigned (the browser needs it). The context and the server
    event are created only while server events are on, and only when
    ``queue_event`` (False when the same person edits step 1 again). A second call
    for the same lead queues nothing new: the outbox refuses the same id twice.
    """
    event_id: str | None = None
    # The id is kept even if queuing fails below, so browser and server agree.
    with _fail_open("lead_id", lead_id=lead.id):
        with db.begin_nested():
            event_id = assign_lead_event_id(db, lead)
    if event_id is None:
        return None
    with _fail_open("lead", lead_id=lead.id):
        with db.begin_nested():
            if queue_event and server_events_active(db):
                ctx = _save_context(db, lead_id=lead.id, meta=meta, request=request)
                _queue(
                    db,
                    payload_input=_lead_payload(
                        lead,
                        ctx,
                        event_id=event_id,
                        email=email,
                        plan=_plan_title(db, lead.plan_id),
                    ),
                    lead_id=lead.id,
                )
    return event_id


def track_booking_request(
    db: Session,
    booking: Booking,
    *,
    meta: MetaIn | None,
    request: RequestContext | None,
) -> str | None:
    """A booking request from the website. Returns the Lead id for the browser.

    Saves the booking's context (which marks it as a website booking, so its first
    payment can become a Purchase) and queues a Lead only if this person's lead has
    none yet. With no linked lead the id is ``lead-<booking token>``.
    """
    event_id: str | None = None
    lead: Lead | None = None
    # The id is kept even if queuing fails below, so browser and server agree.
    with _fail_open("booking_lead_id", booking_reference=booking.booking_reference):
        with db.begin_nested():
            lead = db.execute(
                select(Lead).where(Lead.booking_id == booking.id)
            ).scalar_one_or_none()
            event_id = (
                assign_lead_event_id(db, lead)
                if lead is not None
                else f"lead-{booking.public_token}"
            )
    if event_id is None:
        return None
    with _fail_open("booking_request", booking_reference=booking.booking_reference):
        with db.begin_nested():
            if server_events_active(db):
                ctx = _save_context(db, booking_id=booking.id, meta=meta, request=request)
                plan = _plan_title(db, booking.plan_id)
                if lead is not None:
                    payload_input = _lead_payload(
                        lead, ctx, event_id=event_id, email=booking.email, plan=plan
                    )
                else:
                    payload_input = PayloadInput(
                        event_name=EVENT_LEAD,
                        event_id=event_id,
                        event_time=booking.created_at,
                        phone=booking.phone,
                        email=booking.email,
                        client_ip=ctx.client_ip,
                        user_agent=ctx.user_agent,
                        fbp=ctx.fbp,
                        fbc=ctx.fbc,
                        source_url=ctx.source_url,
                        content_name=plan,
                    )
                _queue(
                    db,
                    payload_input=payload_input,
                    lead_id=lead.id if lead is not None else None,
                    booking_id=booking.id,
                )
    return event_id


def track_purchase(db: Session, booking: Booking, payment: Payment) -> None:
    """The booking's one Purchase, from its first verified payment.

    Call only where money is verified: ``confirm_paid`` (Cashfree confirmed) and
    staff ``record_payment``. Only website bookings (they have a context row) count.
    Any later payment, repeat or reconcile is a no-op (same id).
    """
    if payment.amount_paise <= 0:
        return
    with _fail_open("purchase", booking_reference=booking.booking_reference):
        with db.begin_nested():
            if not server_events_active(db):
                return
            ctx = db.execute(
                select(MetaContext).where(MetaContext.booking_id == booking.id)
            ).scalar_one_or_none()
            if ctx is None:
                return  # staff booking, or made before server events were on
            lead = db.execute(
                select(Lead).where(Lead.booking_id == booking.id)
            ).scalar_one_or_none()
            _queue(
                db,
                payload_input=PayloadInput(
                    event_name=EVENT_PURCHASE,
                    event_id=booking_purchase_event_id(booking),
                    event_time=payment.received_at,
                    phone=booking.phone,
                    email=booking.email,
                    client_ip=ctx.client_ip,
                    user_agent=ctx.user_agent,
                    fbp=ctx.fbp,
                    fbc=ctx.fbc,
                    fbclid=lead.fbclid if lead is not None else None,
                    fbclid_seen_at=lead.landed_at if lead is not None else None,
                    source_url=ctx.source_url,
                    value_paise=payment.amount_paise,
                    content_name=_plan_title(db, booking.plan_id),
                ),
                booking_id=booking.id,
                payment_id=payment.id,
            )


# --- admin: test connection and 7-day summary ---------------------------------------
SUMMARY_WINDOW = timedelta(days=7)
_MESSAGE_MAX = 300


def _meta_error_message(body: str) -> str | None:
    """Meta's ``error.message`` from a JSON body, made safe; None if absent."""
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return None
    error = data.get("error") if isinstance(data, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str):
        return None
    return safe_text(message, secrets=[app_settings.META_CAPI_ACCESS_TOKEN or ""])


def check_connection(db: Session) -> MetaConnectionResult:
    """Check the token against Meta without sending any customer event (R6.5).

    Reads the dataset's id and name. The message is short safe text: never the
    token, and Meta's error text goes through ``safe_text``.
    """
    if not token_configured():
        return MetaConnectionResult(
            ok=False, message="No access token on the server. Add it to .env first."
        )
    row = _row(db)
    pixel_id = row.pixel_id if row is not None else None
    if not pixel_id:
        return MetaConnectionResult(ok=False, message="Save the Pixel ID first.")
    try:
        result = meta_capi.get_meta_client().check_connection(pixel_id=pixel_id)
    except ValueError as exc:  # a bad Graph API version or Pixel ID
        return MetaConnectionResult(ok=False, message=str(exc))
    except Exception as exc:  # noqa: BLE001 - the admin gets a result, never a 500
        log.error("meta_test_connection_failed", error=type(exc).__name__)
        return MetaConnectionResult(ok=False, message="Could not reach Meta. Try again.")

    if result.http_status is None:
        return MetaConnectionResult(
            ok=False, message="Could not reach Meta. Try again in a minute."
        )
    if result.outcome == "sent":
        try:
            data = json.loads(result.body)
        except ValueError:
            data = {}
        name = data.get("name") if isinstance(data, dict) else None
        if isinstance(data, dict) and str(data.get("id", "")) == pixel_id:
            label = safe_text(name) if isinstance(name, str) and name else pixel_id
            message = f"Connected to {label}."
            return MetaConnectionResult(ok=True, message=message[:_MESSAGE_MAX])
        return MetaConnectionResult(
            ok=False, message="Meta answered, but not for this Pixel ID. Check the ID."
        )
    detail = _meta_error_message(result.body)
    message = f"Meta refused the request (HTTP {result.http_status})"
    message = f"{message}: {detail}" if detail else f"{message}."
    return MetaConnectionResult(ok=False, message=message[:_MESSAGE_MAX])


def event_summary(db: Session, *, now: datetime | None = None) -> MetaEventSummary:
    """Server events queued in the last 7 days, by status.

    ``last_failed_at`` is when the latest failed event was queued (rows keep no
    separate failure time).
    """
    since = (now or datetime.now(UTC)) - SUMMARY_WINDOW
    recent = MetaEvent.created_at >= since
    counts = dict(
        db.execute(
            select(MetaEvent.status, func.count()).where(recent).group_by(MetaEvent.status)
        ).all()
    )
    last_sent_at = db.execute(
        select(func.max(MetaEvent.sent_at)).where(recent, MetaEvent.status == "sent")
    ).scalar_one()
    last_failed_at = db.execute(
        select(func.max(MetaEvent.created_at)).where(recent, MetaEvent.status == "failed")
    ).scalar_one()
    return MetaEventSummary(
        sent=counts.get("sent", 0),
        waiting=counts.get("pending", 0) + counts.get("sending", 0),
        failed=counts.get("failed", 0),
        last_sent_at=last_sent_at,
        last_failed_at=last_failed_at,
    )
