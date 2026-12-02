"""Cashfree provider: requests, responses, money and webhook verification.

A fake network (httpx.MockTransport) stands in for Cashfree, so these tests need
no internet and no keys. The response shapes and the webhook signature formula
are the ones proven against the real sandbox (spec cashfree-payments, task 1).
Covers T4, T7, T13 (provider side), T25 (provider side), T34 and T37.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.core.errors import (
    GatewayRejectedError,
    GatewayUnavailableError,
    WebhookPayloadError,
    WebhookSignatureError,
)
from app.core.payment_config import PaymentAccount, PaymentConfig, load_payment_config
from app.integrations.payments import (
    CashfreeProvider,
    ManualProvider,
    OrderRequest,
    PaymentProvider,
    get_payment_provider,
)
from app.integrations.payments.cashfree import paise_to_rupees, rupees_to_paise

SECRET = "test-secret-key-abc"
OTHER_SECRET = "a-completely-different-secret"


def _account(env: str = "sandbox", secret: str = SECRET) -> PaymentAccount:
    return PaymentAccount(
        key="main",
        provider="cashfree",
        env=env,
        app_id="app-id-1",
        secret_key=secret,
        api_version="2023-08-01",
    )


def _request(**overrides) -> OrderRequest:
    values = {
        "provider_order_id": "CCHUL-1126-0001-1",
        "booking_reference": "CCHUL-1126-0001",
        "amount_paise": 50000,
        "customer_phone": "+91 98765 43210",
        "branch_name": "Hulimavu",
        "branch_slug": "hulimavu",
        "return_url": "https://site.example.com/booking-status?token=abc",
        "notify_url": "https://api.example.com/api/v1/webhooks/cashfree/main",
        "expires_at": datetime(2099, 11, 21, 6, 30, tzinfo=UTC),
    }
    values.update(overrides)
    return OrderRequest(**values)


class _Recorder:
    """A fake Cashfree: replies from a routing function and remembers every call."""

    def __init__(self, handler):
        self.calls: list[httpx.Request] = []
        self._handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return self._handler(request)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _provider(handler, **account_overrides) -> tuple[CashfreeProvider, _Recorder]:
    fake = _Recorder(handler)
    return CashfreeProvider(_account(**account_overrides), transport=fake.transport), fake


def _order_ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "cf_order_id": "1481529541876359680",
            "order_id": "CCHUL-1126-0001-1",
            "order_status": "ACTIVE",
            "payment_session_id": "session_abc123",
        },
    )


# --- Money (T4) ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("paise", "rupees"),
    [(50000, "500.00"), (12345, "123.45"), (1, "0.01"), (0, "0.00"), (100, "1.00"),
     (99, "0.99"), (999999999, "9999999.99")],
)
def test_paise_become_an_exact_two_decimal_rupee_string(paise: int, rupees: str) -> None:
    assert paise_to_rupees(paise) == rupees


@pytest.mark.parametrize(
    ("amount", "paise"),
    [(1.0, 100), (500, 50000), ("123.45", 12345), (0.29, 29), (10.34, 1034), (1.1, 110),
     (0, 0), (19999.99, 1999999)],
)
def test_gateway_amounts_become_exact_paise_without_float_drift(amount, paise: int) -> None:
    assert rupees_to_paise(amount) == paise


@pytest.mark.parametrize("bad", [-1, 1.005, "abc", None, True, float("nan"), float("inf"), [1]])
def test_an_invalid_gateway_amount_is_rejected(bad) -> None:
    with pytest.raises(ValueError):
        rupees_to_paise(bad)


@given(st.integers(min_value=0, max_value=10**9))
def test_paise_survive_a_round_trip_through_the_gateway_number_format(paise: int) -> None:
    sent = paise_to_rupees(paise)
    received = json.loads(sent)  # Cashfree hands the amount back as a JSON number
    assert rupees_to_paise(received) == paise


# --- Create order (T37) -------------------------------------------------------------
def test_create_order_sends_what_cashfree_expects() -> None:
    provider, fake = _provider(_order_ok)

    result = provider.create_order(_request())

    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert (call.method, str(call.url)) == ("POST", "https://sandbox.cashfree.com/pg/orders")
    assert call.headers["x-client-id"] == "app-id-1"
    assert call.headers["x-client-secret"] == SECRET
    assert call.headers["x-api-version"] == "2023-08-01"
    body = json.loads(call.content)
    assert body["order_id"] == "CCHUL-1126-0001-1"
    assert body["order_amount"] == "500.00"
    assert body["order_currency"] == "INR"
    assert body["customer_details"] == {
        "customer_id": "CCHUL-1126-0001",
        "customer_phone": "9876543210",  # normalised to 10 digits
    }
    assert body["order_meta"] == {
        "return_url": "https://site.example.com/booking-status?token=abc",
        "notify_url": "https://api.example.com/api/v1/webhooks/cashfree/main",
    }
    assert result.cf_order_id == "1481529541876359680"
    assert result.payment_session_id == "session_abc123"
    assert result.provider_order_id == "CCHUL-1126-0001-1"


def test_the_order_is_tagged_with_the_branch_and_reference_and_no_personal_data() -> None:
    provider, fake = _provider(_order_ok)
    provider.create_order(_request())

    body = json.loads(fake.calls[0].content)
    assert body["order_note"] == "Hulimavu | CCHUL-1126-0001"
    assert body["order_tags"] == {"branch": "hulimavu", "booking_ref": "CCHUL-1126-0001"}
    assert body["order_id"].startswith("CCHUL-1126-0001")
    # The phone is only in customer_details, never in the note or the tags.
    assert "9876543210" not in json.dumps(
        {k: body[k] for k in ("order_note", "order_tags", "order_id")}
    )
    assert "name" not in json.dumps(body["customer_details"]).lower().replace("customer_id", "")


def test_the_order_expiry_is_sent_in_indian_time() -> None:
    provider, fake = _provider(_order_ok)
    provider.create_order(_request(expires_at=datetime(2099, 11, 21, 6, 30, tzinfo=UTC)))
    assert json.loads(fake.calls[0].content)["order_expiry_time"] == "2099-11-21T12:00:00+05:30"


def test_production_accounts_use_the_live_address() -> None:
    provider, fake = _provider(_order_ok, env="production")
    provider.create_order(_request())
    assert str(fake.calls[0].url) == "https://api.cashfree.com/pg/orders"
    assert provider.checkout_mode == "production"


def test_the_sandbox_checkout_mode() -> None:
    assert CashfreeProvider(_account("sandbox")).checkout_mode == "sandbox"


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount_paise": 0},
        {"amount_paise": -5},
        {"expires_at": datetime(2099, 1, 1)},  # naive
        {"expires_at": None},
        {"return_url": ""},
        {"notify_url": ""},
    ],
)
def test_a_bad_order_request_is_a_programming_error_and_sends_nothing(overrides) -> None:
    provider, fake = _provider(_order_ok)
    with pytest.raises(ValueError):
        provider.create_order(_request(**overrides))
    assert fake.calls == []


def test_an_invalid_phone_is_rejected_without_calling_cashfree() -> None:
    provider, fake = _provider(_order_ok)
    with pytest.raises(GatewayRejectedError):
        provider.create_order(_request(customer_phone="12345"))
    assert fake.calls == []


# --- Failures: the booking falls back to manual (T25) -------------------------------
@pytest.mark.parametrize("status", [401, 403, 429, 500, 502, 503])
def test_auth_rate_limit_and_server_errors_mean_unavailable(status: int) -> None:
    provider, fake = _provider(lambda _: httpx.Response(status, json={"message": "nope"}))
    with pytest.raises(GatewayUnavailableError):
        provider.create_order(_request())
    assert len(fake.calls) == 1  # never retried, so one attempt can never make two orders


@pytest.mark.parametrize(
    "error", [httpx.ConnectTimeout("t"), httpx.ReadTimeout("t"), httpx.ConnectError("c")]
)
def test_network_failures_mean_unavailable(error: Exception) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise error

    provider, fake = _provider(handler)
    with pytest.raises(GatewayUnavailableError):
        provider.create_order(_request())
    assert len(fake.calls) == 1


def test_a_validation_error_is_a_rejection_that_names_the_code_only() -> None:
    body = {
        "code": "order_meta.notify_url_invalid",
        "message": "invalid url entered. Value received: https://https://secret-host",
        "type": "invalid_request_error",
    }
    provider, _ = _provider(lambda _: httpx.Response(400, json=body))
    with pytest.raises(GatewayRejectedError) as error:
        provider.create_order(_request())
    assert "order_meta.notify_url_invalid" in str(error.value)
    assert "secret-host" not in str(error.value)  # the response body is never echoed


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"<html>not json</html>"),
        httpx.Response(200, json={"cf_order_id": "1"}),  # no session id
        httpx.Response(200, json={"payment_session_id": "s"}),  # no cf_order_id
        httpx.Response(200, json=["unexpected"]),
        httpx.Response(200, json={"cf_order_id": "1", "payment_session_id": 5}),
    ],
)
def test_a_malformed_success_response_means_unavailable(response: httpx.Response) -> None:
    provider, _ = _provider(lambda _: response)
    with pytest.raises(GatewayUnavailableError):
        provider.create_order(_request())


def test_the_secret_never_appears_in_errors_or_representations() -> None:
    provider, _ = _provider(lambda _: httpx.Response(401, json={"message": "bad key"}))
    with pytest.raises(GatewayUnavailableError) as error:
        provider.create_order(_request())
    assert SECRET not in str(error.value)
    assert SECRET not in repr(_account())
    assert SECRET not in repr(provider.__dict__.get("_account"))


# --- Get order / reconcile (T17-T21 groundwork) -------------------------------------
def _status_handler(order: dict, payments: list):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/payments"):
            return httpx.Response(200, json=payments)
        return httpx.Response(200, json=order)

    return handler


PAID_ORDER = {"order_id": "O-1", "order_status": "PAID", "order_amount": 500.0}
SUCCESS_PAYMENT = {
    "cf_payment_id": "1481539663764191744",
    "payment_status": "SUCCESS",
    "payment_amount": 500.0,
    "payment_currency": "INR",
    "payment_group": "debit_card",
    "payment_time": "2026-12-02T11:59:42+05:30",
    "payment_completion_time": "2026-12-02T12:00:15+05:30",
    "is_captured": True,
}


def test_a_paid_order_and_its_successful_payment() -> None:
    provider, fake = _provider(_status_handler(PAID_ORDER, [SUCCESS_PAYMENT]))

    status = provider.get_order("O-1")

    assert status.state == "paid"
    (payment,) = status.payments
    assert payment.provider_ref == "1481539663764191744"
    assert payment.status == "success"
    assert payment.amount_paise == 50000
    assert payment.currency == "INR"
    assert payment.method == "card"
    assert payment.paid_at == datetime.fromisoformat("2026-12-02T12:00:15+05:30")
    assert [str(c.url) for c in fake.calls] == [
        "https://sandbox.cashfree.com/pg/orders/O-1",
        "https://sandbox.cashfree.com/pg/orders/O-1/payments",
    ]


def test_an_expired_order_with_a_pending_qr_payment_is_not_treated_as_paid() -> None:
    pending = {**SUCCESS_PAYMENT, "payment_status": "PENDING", "payment_group": "upi",
               "is_captured": False}
    provider, _ = _provider(
        _status_handler({**PAID_ORDER, "order_status": "EXPIRED"}, [pending])
    )

    status = provider.get_order("O-1")

    assert status.state == "expired"
    assert [p.status for p in status.payments] == ["pending"]
    assert status.payments[0].method == "upi"


@pytest.mark.parametrize(
    ("cashfree_status", "ours"),
    [("SUCCESS", "success"), ("FAILED", "failed"), ("USER_DROPPED", "dropped"),
     ("PENDING", "pending"), ("NOT_ATTEMPTED", "pending"), ("FLAGGED", "pending"),
     ("CANCELLED", "other"), ("VOID", "other"), ("SOMETHING_NEW", "other")],
)
def test_payment_statuses_map_and_only_success_counts_as_paid(
    cashfree_status: str, ours: str
) -> None:
    payment = {**SUCCESS_PAYMENT, "payment_status": cashfree_status}
    provider, _ = _provider(_status_handler(PAID_ORDER, [payment]))
    assert provider.get_order("O-1").payments[0].status == ours


@pytest.mark.parametrize(
    ("cashfree_state", "ours"),
    [("ACTIVE", "active"), ("PAID", "paid"), ("EXPIRED", "expired"),
     ("TERMINATED", "terminated"), ("TERMINATION_REQUESTED", "terminated"),
     ("WEIRD", "unknown")],
)
def test_order_states_map(cashfree_state: str, ours: str) -> None:
    provider, _ = _provider(
        _status_handler({**PAID_ORDER, "order_status": cashfree_state}, [])
    )
    assert provider.get_order("O-1").state == ours


@pytest.mark.parametrize(
    ("group", "method"),
    [("upi", "upi"), ("debit_card", "card"), ("credit_card", "card"),
     ("net_banking", "other"), ("wallet", "other"), ("", "other")],
)
def test_payment_groups_map_to_our_ledger_methods(group: str, method: str) -> None:
    payment = {**SUCCESS_PAYMENT, "payment_group": group}
    provider, _ = _provider(_status_handler(PAID_ORDER, [payment]))
    assert provider.get_order("O-1").payments[0].method == method


def test_an_order_with_no_attempts_has_no_payments() -> None:
    provider, _ = _provider(
        _status_handler({**PAID_ORDER, "order_status": "ACTIVE"}, [])
    )
    status = provider.get_order("O-1")
    assert (status.state, status.payments) == ("active", ())


def test_an_unreachable_gateway_during_reconcile_is_unavailable_not_unknown() -> None:
    provider, _ = _provider(lambda _: httpx.Response(503))
    with pytest.raises(GatewayUnavailableError):
        provider.get_order("O-1")


@pytest.mark.parametrize(
    "payments",
    [
        [{"payment_status": "SUCCESS", "payment_amount": 1.0}],  # no payment id
        [{**SUCCESS_PAYMENT, "payment_amount": "free"}],
        [{**SUCCESS_PAYMENT, "payment_amount": 1.005}],  # a fraction of a paisa
        {"not": "a list"},
    ],
)
def test_unreadable_payment_data_means_unavailable(payments) -> None:
    provider, _ = _provider(_status_handler(PAID_ORDER, payments))
    with pytest.raises(GatewayUnavailableError):
        provider.get_order("O-1")


def test_an_order_id_is_url_encoded_in_the_path() -> None:
    provider, fake = _provider(_status_handler(PAID_ORDER, []))
    provider.get_order("A/B C")
    assert fake.calls[0].url.raw_path.decode().startswith("/pg/orders/A%2FB%20C")


# --- Webhooks (T7, T10-T12, T34) -----------------------------------------------------
def _signed(body: bytes, secret: str = SECRET, timestamp: str = "1785401067911") -> dict:
    digest = hmac.new(secret.encode(), timestamp.encode() + body, hashlib.sha256).digest()
    return {
        "x-webhook-signature": base64.b64encode(digest).decode(),
        "x-webhook-timestamp": timestamp,
        "x-webhook-version": "2023-08-01",
    }


def _webhook(event_type: str, status: str, **payment_overrides) -> bytes:
    payment = {
        "cf_payment_id": "1481539663764191744",
        "payment_status": status,
        "payment_amount": 500.0,
        "payment_currency": "INR",
        "payment_time": "2026-12-02T11:59:42+05:30",
        "payment_group": "upi",
    }
    payment.update(payment_overrides)
    return json.dumps(
        {
            "type": event_type,
            "event_time": "2026-12-02T12:00:15+05:30",
            "data": {
                "order": {
                    "order_id": "CCHUL-1126-0001-1",
                    "order_amount": 500.0,
                    "order_currency": "INR",
                    "order_tags": {"branch": "hulimavu", "booking_ref": "CCHUL-1126-0001"},
                },
                "payment": payment,
                "customer_details": {"customer_phone": "9876543210"},
            },
        }
    ).encode()


def _verify(body: bytes, headers: dict, secret: str = SECRET):
    return CashfreeProvider(_account(secret=secret)).verify_webhook(body, headers)


def test_a_signed_success_event_is_read() -> None:
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")

    event = _verify(body, _signed(body))

    assert event.kind == "success"
    assert event.provider_order_id == "CCHUL-1126-0001-1"
    assert event.event_key == "PAYMENT_SUCCESS_WEBHOOK:1481539663764191744:SUCCESS"
    assert event.payment is not None
    assert event.payment.amount_paise == 50000
    assert event.payment.method == "upi"
    # The received time is when the payment finished, not when it started.
    assert event.payment.paid_at == datetime.fromisoformat("2026-12-02T12:00:15+05:30")


@pytest.mark.parametrize(
    ("event_type", "status", "kind"),
    [
        ("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS", "success"),
        ("PAYMENT_FAILED_WEBHOOK", "FAILED", "failed"),
        ("PAYMENT_USER_DROPPED_WEBHOOK", "USER_DROPPED", "dropped"),
    ],
)
def test_each_payment_event_type_is_recognised(event_type: str, status: str, kind: str) -> None:
    body = _webhook(event_type, status)
    event = _verify(body, _signed(body))
    assert event.kind == kind
    assert event.event_key == f"{event_type}:1481539663764191744:{status}"


def test_the_dashboard_test_event_is_acknowledged_and_ignored() -> None:
    body = json.dumps({"type": "WEBHOOK", "data": {"test_object": {"x": 1}}}).encode()
    event = _verify(body, _signed(body))
    assert event.kind == "ignored"
    assert event.payment is None and event.provider_order_id is None


def test_an_unknown_future_event_type_is_ignored_not_an_error() -> None:
    body = json.dumps({"type": "REFUND_STATUS_WEBHOOK", "data": {}}).encode()
    assert _verify(body, _signed(body)).kind == "ignored"


def test_the_signature_check_is_case_insensitive_on_header_names() -> None:
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")
    headers = {k.upper(): v for k, v in _signed(body).items()}
    assert _verify(body, headers).kind == "success"


def test_a_wrong_secret_is_rejected() -> None:
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")
    with pytest.raises(WebhookSignatureError):
        _verify(body, _signed(body, secret=OTHER_SECRET))


def test_another_accounts_signature_is_not_accepted() -> None:
    """A delivery signed with account B's key must not pass under account A (T34)."""
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")
    signed_by_b = _signed(body, secret=OTHER_SECRET)
    with pytest.raises(WebhookSignatureError):
        CashfreeProvider(_account(secret=SECRET)).verify_webhook(body, signed_by_b)
    # ...and it does pass under account B's own provider.
    assert CashfreeProvider(_account(secret=OTHER_SECRET)).verify_webhook(
        body, signed_by_b
    ).kind == "success"


def test_a_tampered_body_is_rejected() -> None:
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS", payment_amount=500.0)
    headers = _signed(body)
    tampered = body.replace(b"500.0", b"900.0")
    assert tampered != body
    with pytest.raises(WebhookSignatureError):
        _verify(tampered, headers)


def test_a_changed_timestamp_is_rejected() -> None:
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")
    headers = _signed(body)
    headers["x-webhook-timestamp"] = "1785401067912"
    with pytest.raises(WebhookSignatureError):
        _verify(body, headers)


@pytest.mark.parametrize("missing", ["x-webhook-signature", "x-webhook-timestamp"])
def test_missing_signature_headers_are_rejected(missing: str) -> None:
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")
    headers = _signed(body)
    del headers[missing]
    with pytest.raises(WebhookSignatureError):
        _verify(body, headers)


@pytest.mark.parametrize("signature", ["", "not-base64!!", "é" * 10, "A" * 200])
def test_garbage_signatures_are_rejected(signature: str) -> None:
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")
    headers = {**_signed(body), "x-webhook-signature": signature}
    with pytest.raises(WebhookSignatureError):
        _verify(body, headers)


def test_an_unsigned_body_is_never_parsed() -> None:
    """Verification happens before anything is read from the body."""
    with pytest.raises(WebhookSignatureError):
        _verify(b"this is not even json", {})


def test_a_signed_body_that_is_not_json_is_a_payload_error() -> None:
    body = b"not json at all"
    with pytest.raises(WebhookPayloadError):
        _verify(body, _signed(body))


@pytest.mark.parametrize(
    "mutation",
    [
        lambda d: d["data"].pop("payment"),
        lambda d: d["data"]["payment"].pop("cf_payment_id"),
        lambda d: d["data"]["payment"].pop("payment_status"),
        lambda d: d["data"]["order"].pop("order_id"),
        lambda d: d["data"]["payment"].update(payment_amount="lots"),
        lambda d: d.pop("data"),
    ],
)
def test_a_signed_payment_event_missing_a_required_field_is_a_payload_error(mutation) -> None:
    document = json.loads(_webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS"))
    mutation(document)
    body = json.dumps(document).encode()
    with pytest.raises(WebhookPayloadError):
        _verify(body, _signed(body))


def test_a_signed_body_without_a_type_is_a_payload_error() -> None:
    body = json.dumps({"data": {}}).encode()
    with pytest.raises(WebhookPayloadError):
        _verify(body, _signed(body))


def test_the_event_never_carries_customer_contact_details() -> None:
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")
    event = _verify(body, _signed(body))
    assert "9876543210" not in repr(event)


def test_two_deliveries_of_one_payment_share_an_event_key() -> None:
    """The basis of duplicate protection: the same payment gives the same key (T8)."""
    body = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")
    first = _verify(body, _signed(body, timestamp="1"))
    second = _verify(body, _signed(body, timestamp="2"))
    assert first.event_key == second.event_key


def test_a_later_status_for_the_same_payment_is_a_different_event() -> None:
    pending = _webhook("PAYMENT_FAILED_WEBHOOK", "FAILED")
    success = _webhook("PAYMENT_SUCCESS_WEBHOOK", "SUCCESS")
    assert _verify(pending, _signed(pending)).event_key != _verify(
        success, _signed(success)
    ).event_key


# --- The manual provider and the registry -----------------------------------------------
def test_the_manual_provider_returns_instructions_with_the_amount_and_reference() -> None:
    result = ManualProvider().create_order(
        OrderRequest(
            provider_order_id="CC-1-1", booking_reference="CC-1", amount_paise=75000
        )
    )
    assert result.payment_session_id is None
    assert result.instructions is not None
    assert "Rs.750" in result.instructions
    assert "CC-1" in result.instructions


def test_the_manual_provider_has_nothing_to_reconcile_and_no_webhook() -> None:
    manual = ManualProvider()
    assert manual.get_order("CC-1-1").state == "unknown"
    with pytest.raises(WebhookSignatureError):
        manual.verify_webhook(b"{}", {})


def test_both_providers_satisfy_the_provider_interface() -> None:
    assert isinstance(ManualProvider(), PaymentProvider)
    assert isinstance(CashfreeProvider(_account()), PaymentProvider)


def _config() -> PaymentConfig:
    return load_payment_config(
        {
            "PAYMENT_ACCOUNT_MAIN_PROVIDER": "cashfree",
            "PAYMENT_ACCOUNT_MAIN_ENV": "sandbox",
            "PAYMENT_ACCOUNT_MAIN_APP_ID": "app-id-1",
            "PAYMENT_ACCOUNT_MAIN_SECRET_KEY": SECRET,
            "PAYMENT_DEFAULT_ACCOUNT": "main",
        }
    )


def test_the_registry_returns_the_provider_for_an_account() -> None:
    config = _config()
    assert isinstance(get_payment_provider("main", config=config), CashfreeProvider)
    assert isinstance(get_payment_provider("manual", config=config), ManualProvider)


def test_the_registry_refuses_an_unknown_account() -> None:
    from app.core.payment_config import PaymentConfigError

    with pytest.raises(PaymentConfigError):
        get_payment_provider("ghost", config=_config())


def test_an_order_expiry_far_in_the_future_is_still_sent_correctly() -> None:
    provider, fake = _provider(_order_ok)
    provider.create_order(_request(expires_at=datetime.now(UTC) + timedelta(minutes=15)))
    sent = json.loads(fake.calls[0].content)["order_expiry_time"]
    assert sent.endswith("+05:30")
