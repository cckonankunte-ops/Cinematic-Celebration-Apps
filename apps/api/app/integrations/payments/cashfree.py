"""Cashfree Payment Gateway provider (hosted checkout, API 2023-08-01).

Built from Cashfree's official documentation and verified against the sandbox:
orders, the Get Order / Get Payments responses, and webhook signatures were all
proven with real test payments (see .kiro/specs/cashfree-payments/design.md,
section 1.1).

This is the ONLY module that talks HTTP to Cashfree. Rules it keeps:

* Money is integer paise in our code. Cashfree sends and expects rupees as
  numbers, so amounts are converted with ``Decimal`` and never a float.
* Every call has a short timeout and is never retried, so one attempt can never
  create two orders.
* Nothing personal or secret is logged: no phone, UPI id, request or response
  body, and never the secret key.
* The secret key stays inside the provider instance.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote

import httpx

from app.core.errors import (
    GatewayRejectedError,
    GatewayUnavailableError,
    WebhookPayloadError,
    WebhookSignatureError,
)
from app.core.logging import get_logger
from app.core.payment_config import PaymentAccount
from app.core.phone import normalize_indian_mobile
from app.integrations.payments.base import (
    GatewayPayment,
    OrderRequest,
    OrderResult,
    OrderStateKind,
    OrderStatus,
    PaymentStatusKind,
    WebhookEvent,
    WebhookKind,
)

log = get_logger("app.integrations.cashfree")

IST = timezone(timedelta(hours=5, minutes=30))

BASE_URLS = {
    "sandbox": "https://sandbox.cashfree.com/pg",
    "production": "https://api.cashfree.com/pg",
}

_PAYMENT_STATUS: dict[str, PaymentStatusKind] = {
    "SUCCESS": "success",
    "FAILED": "failed",
    "USER_DROPPED": "dropped",
    # Not final: never treat these as paid.
    "PENDING": "pending",
    "NOT_ATTEMPTED": "pending",
    "FLAGGED": "pending",
}

_ORDER_STATE: dict[str, OrderStateKind] = {
    "ACTIVE": "active",
    "PAID": "paid",
    "EXPIRED": "expired",
    "TERMINATED": "terminated",
    "TERMINATION_REQUESTED": "terminated",
}

_WEBHOOK_KIND: dict[str, WebhookKind] = {
    "PAYMENT_SUCCESS_WEBHOOK": "success",
    "PAYMENT_FAILED_WEBHOOK": "failed",
    "PAYMENT_USER_DROPPED_WEBHOOK": "dropped",
}

# Cashfree's payment_group mapped to our ledger method.
_METHOD_BY_GROUP = {
    "upi": "upi",
    "debit_card": "card",
    "credit_card": "card",
    "prepaid_card": "card",
}

_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


# --- Money ----------------------------------------------------------------------
def paise_to_rupees(paise: int) -> str:
    """Integer paise as Cashfree's rupee amount with exactly two decimals."""
    return str((Decimal(paise) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def rupees_to_paise(amount: object) -> int:
    """Cashfree's rupee number or text as integer paise, exactly.

    Cashfree returns amounts as JSON numbers (``1.0``). They are read through
    their text form so no binary float error can creep in. An amount that is not
    a whole number of paise is rejected rather than rounded.
    """
    if isinstance(amount, bool) or not isinstance(amount, int | float | str | Decimal):
        raise ValueError("amount is not a number")
    try:
        paise = Decimal(str(amount)) * 100
    except InvalidOperation as exc:
        raise ValueError("amount is not a number") from exc
    if not paise.is_finite() or paise < 0 or paise != paise.to_integral_value():
        raise ValueError("amount is not a whole number of paise")
    return int(paise)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)


def _payment_from_data(item: Mapping[str, Any], paid_at: datetime | None) -> GatewayPayment:
    """Build a GatewayPayment from a Cashfree payment object (API or webhook)."""
    ref = item["cf_payment_id"]
    status = _PAYMENT_STATUS.get(str(item["payment_status"]).upper(), "other")
    return GatewayPayment(
        provider_ref=str(ref),
        status=status,
        amount_paise=rupees_to_paise(item["payment_amount"]),
        currency=str(item.get("payment_currency") or "INR"),
        method=_METHOD_BY_GROUP.get(str(item.get("payment_group") or ""), "other"),
        paid_at=paid_at,
    )


class CashfreeProvider:
    """Cashfree for one payment account (its own App ID, secret and mode)."""

    name = "cashfree"

    def __init__(
        self, account: PaymentAccount, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._account = account
        self._secret = account.secret_key
        self._base_url = BASE_URLS[account.env]
        # Tests pass a fake transport; production uses the real network.
        self._transport = transport

    @property
    def checkout_mode(self) -> str:
        """The mode the browser SDK must start in: ``sandbox`` or ``production``."""
        return self._account.env

    # --- HTTP -----------------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-api-version": self._account.api_version,
            "x-client-id": self._account.app_id,
            "x-client-secret": self._secret,
        }

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        account = self._account.key
        try:
            with httpx.Client(
                base_url=self._base_url, timeout=_TIMEOUT, transport=self._transport
            ) as client:
                response = client.request(method, path, json=body, headers=self._headers())
        except httpx.HTTPError as exc:
            log.warning("cashfree_unreachable", account=account, error=type(exc).__name__)
            raise GatewayUnavailableError() from exc

        status = response.status_code
        if status in (401, 403):
            # Wrong or revoked keys, or a mode mismatch. Customers fall back to
            # manual payment; the operator must fix the account settings.
            log.error("cashfree_auth_failed", account=account, status=status)
            raise GatewayUnavailableError()
        if status == 429 or status >= 500:
            log.warning("cashfree_unavailable", account=account, status=status)
            raise GatewayUnavailableError()
        if status >= 400:
            code = self._error_code(response)
            log.warning("cashfree_rejected", account=account, status=status, code=code)
            raise GatewayRejectedError(f"Cashfree rejected the request ({code}).")
        try:
            return response.json()
        except ValueError as exc:
            log.warning("cashfree_bad_response", account=account, status=status)
            raise GatewayUnavailableError() from exc

    @staticmethod
    def _error_code(response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            return "unknown"
        code = body.get("code") if isinstance(body, dict) else None
        return str(code) if code else "unknown"

    # --- Orders -----------------------------------------------------------------------
    def create_order(self, request: OrderRequest) -> OrderResult:
        if request.amount_paise <= 0:
            raise ValueError("An online payment amount must be above zero.")
        if request.expires_at is None or request.expires_at.tzinfo is None:
            raise ValueError("An order needs a timezone-aware expiry time.")
        if not request.return_url or not request.notify_url:
            raise ValueError("An order needs a return URL and a notify URL.")
        phone = normalize_indian_mobile(request.customer_phone)
        if phone is None:
            raise GatewayRejectedError("The customer phone number is not valid.")

        body = {
            "order_id": request.provider_order_id,
            "order_amount": paise_to_rupees(request.amount_paise),
            "order_currency": "INR",
            "order_expiry_time": request.expires_at.astimezone(IST).isoformat(
                timespec="seconds"
            ),
            # The branch is visible in the Cashfree dashboard for every order.
            "order_note": f"{request.branch_name} | {request.booking_reference}",
            "order_tags": {
                "branch": request.branch_slug,
                "booking_ref": request.booking_reference,
            },
            "customer_details": {
                "customer_id": request.booking_reference,
                "customer_phone": phone,
            },
            "order_meta": {
                "return_url": request.return_url,
                "notify_url": request.notify_url,
            },
        }
        data = self._request("POST", "/orders", body)
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("payment_session_id"), str)
            or not data.get("cf_order_id")
        ):
            log.warning("cashfree_bad_order_response", account=self._account.key)
            raise GatewayUnavailableError()
        return OrderResult(
            provider_order_id=request.provider_order_id,
            cf_order_id=str(data["cf_order_id"]),
            payment_session_id=data["payment_session_id"],
        )

    def get_order(self, provider_order_id: str) -> OrderStatus:
        order_path = f"/orders/{quote(provider_order_id, safe='')}"
        order = self._request("GET", order_path)
        payments = self._request("GET", f"{order_path}/payments")
        if not isinstance(order, dict) or not isinstance(payments, list):
            log.warning("cashfree_bad_order_status", account=self._account.key)
            raise GatewayUnavailableError()
        state = _ORDER_STATE.get(str(order.get("order_status", "")).upper(), "unknown")
        try:
            parsed = tuple(
                _payment_from_data(item, _parse_time(item.get("payment_completion_time")))
                for item in payments
            )
        except (KeyError, TypeError, ValueError) as exc:
            log.warning("cashfree_bad_payment_data", account=self._account.key)
            raise GatewayUnavailableError() from exc
        return OrderStatus(provider_order_id=provider_order_id, state=state, payments=parsed)

    # --- Webhooks ---------------------------------------------------------------------
    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        lowered = {key.lower(): value for key, value in headers.items()}
        signature = lowered.get("x-webhook-signature", "")
        timestamp = lowered.get("x-webhook-timestamp", "")
        if not signature or not timestamp:
            raise WebhookSignatureError()

        # Proven in the sandbox: base64(HMAC-SHA256(secret, timestamp + rawBody)).
        digest = hmac.new(
            self._secret.encode(), timestamp.encode() + raw_body, hashlib.sha256
        ).digest()
        expected = base64.b64encode(digest)
        if not hmac.compare_digest(expected, signature.encode("utf-8", "replace")):
            raise WebhookSignatureError()

        try:
            body = json.loads(raw_body)
            event_type = str(body["type"])
        except (ValueError, KeyError, TypeError) as exc:
            raise WebhookPayloadError() from exc
        kind = _WEBHOOK_KIND.get(event_type)
        if kind is None:
            # For example the dashboard's test button (type WEBHOOK).
            return WebhookEvent(event_key=f"{event_type}:ignored", kind="ignored")

        try:
            data = body["data"]
            order_id = str(data["order"]["order_id"])
            payment_data = data["payment"]
            # event_time is when the payment finished; payment_time is when the
            # customer started paying.
            paid_at = _parse_time(body.get("event_time")) or _parse_time(
                payment_data.get("payment_time")
            )
            payment = _payment_from_data(payment_data, paid_at)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise WebhookPayloadError() from exc

        # No idempotency header exists in this webhook version, so identify the
        # event by what it says: its type, the payment and the payment's status.
        event_key = f"{event_type}:{payment.provider_ref}:{payment_data['payment_status']}"
        return WebhookEvent(
            event_key=event_key, kind=kind, provider_order_id=order_id, payment=payment
        )
