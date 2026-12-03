"""PaymentProvider seam.

Everything that talks to a payment gateway sits behind this small interface, so
the booking, ledger and admin code never mention a specific gateway. Two
providers exist: ``ManualProvider`` (UPI instructions, staff confirm the money)
and ``CashfreeProvider`` (hosted checkout, webhooks). A future gateway is one new
module registered in ``app.integrations.payments``.

The data classes below are plain and immutable. Amounts are always integer
paise; a provider converts to and from the gateway's own format internally.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable


@dataclass(frozen=True)
class OrderRequest:
    """What a provider needs to start one payment attempt.

    ``customer_phone`` is the only customer detail sent to a gateway. The branch
    name and slug travel with the order so the gateway dashboard shows which
    branch each payment belongs to (no personal data in them).
    """

    provider_order_id: str
    booking_reference: str
    amount_paise: int
    customer_phone: str = ""
    branch_name: str = ""
    branch_slug: str = ""
    return_url: str = ""
    notify_url: str = ""
    expires_at: datetime | None = None


@dataclass(frozen=True)
class OrderResult:
    """The outcome of creating an order."""

    provider_order_id: str
    cf_order_id: str | None = None
    # What the customer page needs to open the gateway checkout.
    payment_session_id: str | None = field(default=None, repr=False)
    # Manual provider only: the instructions text shown to the customer.
    instructions: str | None = None


PaymentStatusKind = Literal["success", "failed", "pending", "dropped", "other"]


@dataclass(frozen=True)
class GatewayPayment:
    """One payment attempt as reported by the gateway."""

    provider_ref: str  # the gateway's payment id
    status: PaymentStatusKind
    amount_paise: int
    currency: str
    method: str  # upi | card | other (our ledger method)
    paid_at: datetime | None = None


OrderStateKind = Literal["active", "paid", "expired", "terminated", "unknown"]


@dataclass(frozen=True)
class OrderStatus:
    """The gateway's view of an order and its payment attempts."""

    provider_order_id: str
    state: OrderStateKind
    payments: tuple[GatewayPayment, ...] = ()


WebhookKind = Literal["success", "failed", "dropped", "ignored"]


@dataclass(frozen=True)
class WebhookEvent:
    """A verified, parsed webhook.

    ``event_key`` identifies the event for de-duplication. ``ignored`` events (for
    example a dashboard test) carry no payment and are acknowledged and dropped.
    """

    event_key: str
    kind: WebhookKind
    provider_order_id: str | None = None
    payment: GatewayPayment | None = None


@runtime_checkable
class PaymentProvider(Protocol):
    """The interface the payment services depend on."""

    name: str

    def create_order(self, request: OrderRequest) -> OrderResult:
        """Start a payment attempt. Raises GatewayUnavailableError / GatewayRejectedError."""
        ...

    def get_order(self, provider_order_id: str) -> OrderStatus:
        """Ask the gateway for an order's state and payments (for reconciliation)."""
        ...

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        """Check the signature and parse a webhook.

        Raises WebhookSignatureError (bad or missing signature) or
        WebhookPayloadError (signed but unreadable). Never logs the body.
        """
        ...
