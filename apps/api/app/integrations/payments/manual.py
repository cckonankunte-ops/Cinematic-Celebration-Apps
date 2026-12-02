"""Manual payment provider (no gateway).

A customer booking is a *request*: the ManualProvider returns UPI payment
instructions and the booking stays ``pending`` for PENDING_HOLD_MINUTES. Staff
check the money, record the advance in the admin panel and accept or reject the
booking. It is also the fallback when a gateway is unavailable.
"""

from __future__ import annotations

from collections.abc import Mapping

from app.core.config import settings
from app.core.errors import WebhookSignatureError
from app.integrations.payments.base import (
    OrderRequest,
    OrderResult,
    OrderStatus,
    WebhookEvent,
)


class ManualProvider:
    """No external gateway: UPI instructions only."""

    name = "manual"

    def create_order(self, request: OrderRequest) -> OrderResult:
        """Return UPI payment instructions for the given advance amount."""
        rupees = request.amount_paise // 100
        instructions = (
            f"Pay Rs.{rupees} advance via UPI to {settings.MANUAL_UPI_VPA} and share "
            f"the payment reference along with your booking reference "
            f"{request.booking_reference} with our team on WhatsApp. Your slot is held "
            f"for {settings.PENDING_HOLD_MINUTES} minutes."
        )
        return OrderResult(
            provider_order_id=request.provider_order_id, instructions=instructions
        )

    def get_order(self, provider_order_id: str) -> OrderStatus:
        """Nothing to ask: manual payments are tracked in the ledger by staff."""
        return OrderStatus(provider_order_id=provider_order_id, state="unknown")

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        """A manual account has no webhook, so every delivery is refused."""
        raise WebhookSignatureError("This payment account does not accept webhooks.")
