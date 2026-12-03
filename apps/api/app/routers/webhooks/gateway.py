"""Payment gateway webhooks.

Public by design: the caller is the gateway, authenticated only by its signature
(checked in the provider over the raw body). No cookie, origin or role checks
apply. Every order carries its own ``notify_url`` pointing here.

Status codes: 401 bad signature, 404 unknown account, 400 unreadable body, 503 when
a success could not be confirmed (the gateway retries), 200 for everything handled,
duplicate, ignored or about an order we do not know.
"""

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.errors import NotFoundError, WebhookPayloadError
from app.core.payment_config import PaymentConfigError, get_payment_config
from app.services import email as email_service
from app.services import payment_gateway as gateway_service

router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])

MAX_BODY_BYTES = 64 * 1024


class WebhookAck(BaseModel):
    outcome: str


@router.post("/{provider}/{account}", response_model=WebhookAck)
async def receive_webhook(
    provider: str,
    account: str,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> WebhookAck:
    """Receive one gateway webhook for the named payment account."""
    try:
        configured = get_payment_config().get(account)
    except PaymentConfigError:
        raise NotFoundError("Unknown payment account.") from None
    if configured.provider != provider or configured.is_manual:
        raise NotFoundError("Unknown payment account.")

    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise WebhookPayloadError("Webhook body is too large.")

    result = gateway_service.handle_webhook(
        db, account_key=account, raw_body=raw, headers=dict(request.headers)
    )
    if result.accepted_now and result.booking_id is not None:
        background_tasks.add_task(email_service.send_confirmation, result.booking_id)
    return WebhookAck(outcome=result.outcome)
