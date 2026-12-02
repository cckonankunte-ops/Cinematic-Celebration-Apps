"""Throwaway Cashfree SANDBOX probe (task 1 of the cashfree-payments spec).

Purpose: prove, against the real sandbox, the details the spec marks
"verify in sandbox" before any application code depends on them:

  * the order API accepts our request, and which fields come back;
  * the order-id, order-note and order-tag limits;
  * the Get Order and Get Payments response shapes;
  * the webhook headers, JSON field names and the signature formula.

It uses only the Python standard library. It writes captured data to the
git-ignored folder ``.cashfree_probe/`` (sandbox test data only). It NEVER
stores your keys: they are read from environment variables you set in your
terminal session. Delete this file once the findings are recorded in
``.kiro/specs/cashfree-payments/design.md`` (task 1.3).

Use SANDBOX keys only. Commands (run from the New_Application folder):

  python scripts/cashfree_probe.py order [--notify-url URL] [--amount 1.00]
  python scripts/cashfree_probe.py status ORDER_ID
  python scripts/cashfree_probe.py listen [--port 8099]

Environment variables (set them in the terminal, do not put them in a file):

  CASHFREE_PROBE_APP_ID        sandbox App ID
  CASHFREE_PROBE_SECRET_KEY    sandbox Secret Key
  CASHFREE_PROBE_API_VERSION   optional, default 2023-08-01
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

BASE_URL = "https://sandbox.cashfree.com/pg"
OUT_DIR = Path(".cashfree_probe")
IST = timezone(timedelta(hours=5, minutes=30))


def _creds() -> tuple[str, str, str]:
    app_id = os.environ.get("CASHFREE_PROBE_APP_ID", "")
    secret = os.environ.get("CASHFREE_PROBE_SECRET_KEY", "")
    version = os.environ.get("CASHFREE_PROBE_API_VERSION", "2023-08-01")
    if not app_id or not secret:
        sys.exit(
            "Set CASHFREE_PROBE_APP_ID and CASHFREE_PROBE_SECRET_KEY first "
            "(sandbox keys only)."
        )
    return app_id, secret, version


def _mask(value: object, keep: int = 6) -> object:
    """Hide most of a session id so it is not left in the terminal history."""
    if isinstance(value, str) and len(value) > keep * 2:
        return f"{value[:keep]}...{value[-keep:]}"
    return value


def _call(method: str, path: str, body: dict | None = None) -> tuple[int, object]:
    app_id, secret, version = _creds()
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-api-version": version,
            "x-client-id": app_id,
            "x-client-secret": secret,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        text = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(text)
        except ValueError:
            return exc.code, text


def _shape(value: object, depth: int = 0) -> object:
    """Describe a JSON value by its keys and types, hiding the actual values."""
    if isinstance(value, dict):
        return {k: _shape(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_shape(value[0], depth + 1)] if value else []
    return type(value).__name__


def cmd_order(args: argparse.Namespace) -> None:
    order_id = f"PROBE-{int(time.time())}-1"
    expiry = (datetime.now(IST) + timedelta(minutes=args.expiry_minutes)).isoformat(
        timespec="seconds"
    )
    meta: dict[str, str] = {"return_url": args.return_url}
    if args.notify_url:
        meta["notify_url"] = args.notify_url
    body = {
        "order_id": order_id,
        "order_amount": args.amount,  # rupees as a 2-decimal string
        "order_currency": "INR",
        "order_expiry_time": expiry,
        "order_note": "Hulimavu | PROBE-REF",
        "order_tags": {"branch": "hulimavu", "booking_ref": "PROBE-REF"},
        "customer_details": {
            "customer_id": "PROBE-REF",
            "customer_phone": "9999999999",
        },
        "order_meta": meta,
    }
    status, payload = _call("POST", "/orders", body)
    print(f"HTTP {status}")
    if status >= 400 or not isinstance(payload, dict):
        print(json.dumps(payload, indent=2))
        print("\nThe order was REJECTED. Note the message above: it tells us the limits.")
        return

    print("Response fields (values hidden except these):")
    print(json.dumps(_shape(payload), indent=2))
    print("\norder_id        :", payload.get("order_id"))
    print("cf_order_id     :", payload.get("cf_order_id"))
    print("order_status    :", payload.get("order_status"))
    print("order_expiry    :", payload.get("order_expiry_time"))
    print("order_tags      :", payload.get("order_tags"))
    print("order_note      :", payload.get("order_note"))
    print("payment_session :", _mask(payload.get("payment_session_id")))

    OUT_DIR.mkdir(exist_ok=True)
    session_id = payload.get("payment_session_id", "")
    page = OUT_DIR / "checkout.html"
    page.write_text(
        "<!doctype html><meta charset='utf-8'><title>Cashfree sandbox probe</title>"
        "<h1>Cashfree sandbox checkout probe</h1>"
        f"<p>Order <code>{order_id}</code></p>"
        "<button id='pay'>Pay with Cashfree (sandbox)</button>"
        "<script src='https://sdk.cashfree.com/js/v3/cashfree.js'></script>"
        "<script>"
        "const cashfree = Cashfree({ mode: 'sandbox' });"
        "document.getElementById('pay').addEventListener('click', () => {"
        f" cashfree.checkout({{ paymentSessionId: {json.dumps(session_id)},"
        " redirectTarget: '_self' });"
        "});</script>",
        encoding="utf-8",
    )
    (OUT_DIR / "last_order_id.txt").write_text(order_id, encoding="utf-8")
    print(f"\nWrote {page}. Serve it and open it to pay:")
    print("  cd .cashfree_probe && python -m http.server 8000")
    print(f"Then check the result with:  python scripts/cashfree_probe.py status {order_id}")


def cmd_status(args: argparse.Namespace) -> None:
    order_id = args.order_id or (OUT_DIR / "last_order_id.txt").read_text().strip()
    for label, path in (
        ("GET order", f"/orders/{order_id}"),
        ("GET payments", f"/orders/{order_id}/payments"),
    ):
        status, payload = _call("GET", path)
        print(f"\n=== {label}  HTTP {status}")
        if isinstance(payload, (dict, list)):
            print("shape:", json.dumps(_shape(payload), indent=2))
            print("values:", json.dumps(_redact(payload), indent=2))
        else:
            print(payload)


def _redact(value: object) -> object:
    """Keep ids, statuses and amounts; mask session ids and personal fields."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key == "payment_session_id":
                out[key] = _mask(item)
            elif key in {"customer_phone", "customer_email", "customer_name", "upi_id"}:
                out[key] = "***"
            else:
                out[key] = _redact(item)
        return out
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _candidates(secret: str, timestamp: str, raw: bytes) -> dict[str, str]:
    """The signature formulas worth trying; the first match is the right one."""
    key = secret.encode()
    return {
        "base64(HMAC-SHA256(timestamp + rawBody))": base64.b64encode(
            hmac.new(key, timestamp.encode() + raw, hashlib.sha256).digest()
        ).decode(),
        "base64(HMAC-SHA256(rawBody))": base64.b64encode(
            hmac.new(key, raw, hashlib.sha256).digest()
        ).decode(),
    }


def cmd_listen(args: argparse.Namespace) -> None:
    _app_id, secret, _version = _creds()
    folder = OUT_DIR / "webhooks"
    folder.mkdir(parents=True, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("content-length", "0"))
            raw = self.rfile.read(length)
            headers = {k.lower(): v for k, v in self.headers.items()}
            received = headers.get("x-webhook-signature", "")
            timestamp = headers.get("x-webhook-timestamp", "")
            matched = [
                name
                for name, value in _candidates(secret, timestamp, raw).items()
                if hmac.compare_digest(value, received)
            ]
            stamp = f"{int(time.time() * 1000)}"
            record = {
                "path": self.path,
                "headers": {
                    k: v
                    for k, v in headers.items()
                    if k.startswith("x-") or k in {"content-type", "content-length"}
                },
                "signature_matches": matched,
                "body": json.loads(raw or b"null"),
            }
            (folder / f"{stamp}.json").write_text(json.dumps(record, indent=2))
            print(f"\n--- webhook {stamp}  path={self.path}")
            print("headers      :", sorted(record["headers"]))
            print("version      :", headers.get("x-webhook-version"))
            print("attempt      :", headers.get("x-webhook-attempt"))
            print("idempotency  :", "x-idempotency-key" in headers)
            print("signature OK :", matched or "NO FORMULA MATCHED")
            print("body shape   :", json.dumps(_shape(record["body"]), indent=2))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args: object) -> None:  # silence default access log
            return

    print(f"Listening on 0.0.0.0:{args.port}. Make the port PUBLIC, then register")
    print("  https://<forwarded-url>/webhook   in the sandbox dashboard.")
    print(f"Captured webhooks are saved under {folder}/ (git-ignored). Ctrl+C to stop.")
    HTTPServer(("0.0.0.0", args.port), Handler).serve_forever()  # noqa: S104


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    order = sub.add_parser("order", help="create a sandbox order and a checkout page")
    order.add_argument("--amount", default="1.00", help='rupees, e.g. "1.00"')
    order.add_argument("--notify-url", default="", help="public https webhook URL")
    order.add_argument("--return-url", default="https://example.com/return")
    order.add_argument(
        "--expiry-minutes", type=int, default=60, help="how long the order stays payable"
    )
    order.set_defaults(func=cmd_order)

    status = sub.add_parser("status", help="show the order and its payments")
    status.add_argument("order_id", nargs="?", default="")
    status.set_defaults(func=cmd_status)

    listen = sub.add_parser("listen", help="receive and verify sandbox webhooks")
    listen.add_argument("--port", type=int, default=8099)
    listen.set_defaults(func=cmd_listen)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
