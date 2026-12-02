# Online payments (architecture notes)

Operations steps are in `OPS_RUNBOOK.md` section 9. The full design and the
sandbox findings are in `.kiro/specs/cashfree-payments/design.md`.

## Pieces

| Where | What |
|---|---|
| `app/core/payment_config.py` | Reads `PAYMENT_ACCOUNT_<KEY>_*`, the default account and the branch mapping from env. A built-in `manual` account always exists. |
| `app/integrations/payments/` | `PaymentProvider` interface, `ManualProvider`, `CashfreeProvider`. The only code that talks to a gateway. |
| `app/services/payment_gateway.py` | All money rules: amount, checkout, webhook handling, reconcile, expiry. |
| `app/routers/webhooks/gateway.py` | `POST /api/v1/webhooks/{provider}/{account}`. Public; trusted only by signature. |
| `app/routers/public/bookings.py` | `POST /public/bookings/{token}/pay`, and `?refresh=true` on the status lookup. |
| `app/jobs/expire_pending.py` | Cron every minute: manual expiry, then gateway reconcile-before-expiry. |
| `payment_orders`, `payment_webhook_events` | One row per payment attempt; one row per handled gateway event. |

## Rules that keep money safe

- The server computes the amount. The browser sends only IDs.
- A success webhook is never trusted on its own: the gateway is asked for the
  order first, and the amount recorded is the gateway's, not the webhook's.
- `confirm_paid` is the only place an online payment enters the ledger. It locks
  the booking, records the payment once (a unique index on provider, account and
  payment id backs this up) and accepts the booking in the same transaction.
- A repeated, concurrent or out-of-order webhook changes nothing twice.
- A booking is never expired while money is recorded on it, a payment is in
  flight, or the gateway cannot be reached.
- Money that lands on a booking that cannot keep it stays in the ledger and is
  flagged `payment_needs_refund` for a manual refund.

## Booking states with online payment

```
customer submits ──► pending (slot held, hold_expires_at)
   │                    │ payment confirmed          │ hold + grace over, no payment
   │                    ▼                            ▼
   │                 accepted                     expired
   │ gateway down
   ▼
 pending, payment_mode = manual (staff accept after seeing the UPI money)
```

A late payment on an `expired` booking reinstates it if the slot is still free;
otherwise it is flagged for refund.
