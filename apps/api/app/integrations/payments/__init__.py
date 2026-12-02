"""Payments integration package.

``get_payment_provider(account_key)`` returns the provider for one payment account
(see ``app.core.payment_config``): the built-in ``manual`` account uses
``ManualProvider`` and a Cashfree account uses ``CashfreeProvider`` built from that
account's own credentials. A future gateway is one new module added to the
selection below; no service or router needs to change.
"""

from __future__ import annotations

import httpx

from app.core.payment_config import MANUAL_ACCOUNT, PaymentConfig, get_payment_config
from app.integrations.payments.base import (
    GatewayPayment,
    OrderRequest,
    OrderResult,
    OrderStatus,
    PaymentProvider,
    WebhookEvent,
)
from app.integrations.payments.cashfree import CashfreeProvider
from app.integrations.payments.manual import ManualProvider


def get_payment_provider(
    account_key: str = MANUAL_ACCOUNT,
    *,
    config: PaymentConfig | None = None,
    transport: httpx.BaseTransport | None = None,
) -> PaymentProvider:
    """The provider for a payment account.

    ``config`` and ``transport`` exist for tests (a fixed configuration and a fake
    network); callers in the app pass only the account key.
    """
    account = (config or get_payment_config()).get(account_key)
    if account.provider == "cashfree":
        return CashfreeProvider(account, transport=transport)
    return ManualProvider()


__all__ = [
    "CashfreeProvider",
    "GatewayPayment",
    "ManualProvider",
    "OrderRequest",
    "OrderResult",
    "OrderStatus",
    "PaymentProvider",
    "WebhookEvent",
    "get_payment_provider",
]
