# Tasks: Cashfree online payments

Branch: `feat/cashfree-payments`. Each task ends with `ruff`, `pytest`, `eslint`
and `vitest` clean. Tests listed in `requirements.md` (T1 to T32) are covered by
the tasks noted.

- [x] 1. Prove the Cashfree details in sandbox (no app code depends on guesses)
  - [x] 1.1 Owner: create sandbox App ID and Secret Key in the Cashfree
        dashboard and keep them out of chat and git (set in the terminal only)
  - [x] 1.2 Throwaway probe created orders, paid them with test credentials,
        and captured real webhooks. Findings are in `design.md` section 1.1
  - [x] 1.3 Probe script deleted

- [x] 2. Configuration
  - [x] 2.1 `core/payment_config.py`: load `PAYMENT_ACCOUNT_<KEY>_*`, the default
        account and `PAYMENT_BRANCH_ACCOUNTS` into a registry; built-in `manual`
        account; startup validation per R9.2 (no secret in errors)
  - [x] 2.2 Add `GATEWAY_HOLD_MINUTES` (15), `GATEWAY_GRACE_MINUTES` (10),
        `ONLINE_ADVANCE_MIN_PAISE`, `PUBLIC_SITE_URL`, `PUBLIC_API_URL`
        (validated as an HTTPS URL with no doubled slashes) to `core/config.py`
  - [x] 2.3 Update `.env.example` with every variable (no real values)
  - [x] 2.4 Tests: T29, T33, T35, T36

- [x] 3. Database migration `0028_add_cashfree_payments`
        (the `payment-history` spec is built first and takes `0027`; use the next
        free number if that changes)
  - [x] 3.1 `bookings.payment_mode`, `bookings.hold_expires_at`
  - [x] 3.2 `payment_orders` (with `account_key`) and `payment_webhook_events`
        (with `account_key`) with named constraints
  - [x] 3.3 `payments.provider_account` column and the
        `uq_payments_provider_ref` partial unique index on
        `(provider, provider_account, provider_ref)`
  - [x] 3.4 Extend `ck_booking_events_type` with `payment_failed` and
        `payment_needs_refund`
  - [x] 3.5 Models and downgrade; update `tests/integration/test_schema_integrity.py`
  - [x] 3.6 Run upgrade, downgrade, upgrade against real Postgres

- [x] 4. Provider interface and Manual provider
  - [x] 4.1 New dataclasses and Protocol in `integrations/payments/base.py`
  - [x] 4.2 Adapt `ManualProvider` (instructions text moves into `OrderResult`)
  - [x] 4.3 Provider registry; `get_payment_provider(account_key)` and
        `resolve_account(location)` (branch mapping, else default). Tests: T33, T39
  - [x] 4.4 Add `GatewayUnavailableError` and `GatewayRejectedError`
  - [x] 4.5 Tests: T26 (manual path unchanged)

- [x] 5. Cashfree provider (`integrations/payments/cashfree.py`)
  - [x] 5.1 Promote `httpx==0.28.1` to a runtime dependency (one-line reason in
        the PR: already pinned for tests, avoids hand-rolled HTTP)
  - [x] 5.2 `create_order` with exact Decimal amount, expiry, return and notify
        URLs (notify URL includes the account), branch note and tags, short
        timeouts, no retries. Tests: T37
  - [x] 5.3 `get_order` (order + payments) mapped to our enums
  - [x] 5.4 `verify_webhook`: HMAC check, parse, event keys
  - [x] 5.5 Tests with `httpx.MockTransport`: T4, T7, T13 (provider side)

- [x] 6. Gateway service (`services/payment_gateway.py`)
  - [x] 6.1 `online_advance_paise` (rule, floor â‚¹500, cap at total). Tests: T3
  - [x] 6.2 `start_checkout` and order attempts. Tests: T15 (retry)
  - [x] 6.3 `confirm_paid` as one transaction with row lock and idempotency.
        Tests: T6, T8, T9, T14, T16
  - [x] 6.4 Late and inactive booking handling. Tests: T23, T24
  - [x] 6.5 `handle_webhook` (verify, de-duplicate, confirm via Get Order,
        ordering rules, amount mismatch). Tests: T7, T10, T11, T12, T13
  - [x] 6.6 `reconcile_booking` and `reconcile_before_expiry`. Tests: T17 to T22

- [x] 7. Wire into customer booking creation
  - [x] 7.1 `create_customer_booking`: set channel, `hold_expires_at`, online
        amount in `advance_paise`; after commit call the gateway, fall back to
        manual on `GatewayUnavailableError`. Tests: T1, T2, T5, T25
  - [x] 7.2 Extend `CustomerBookingResult` and `PublicBookingStatus`
  - [x] 7.3 `POST /public/bookings/{token}/pay` with rate limit. Tests: T15, T28

- [x] 8. Webhook endpoint
  - [x] 8.1 `routers/webhooks/gateway.py` for `/api/v1/webhooks/{provider}/{account}`,
        size cap, status codes per design
  - [x] 8.2 Register in `main.py`; confirm no origin or role dependency applies
  - [x] 8.3 Tests: T7, T8, T12, T28, T30, T34, T38 (end to end through TestClient)

- [x] 9. Expiry job
  - [x] 9.1 Manual pass unchanged; add the gateway pass with reconcile
  - [x] 9.2 Tests: T17 to T22; existing `test_expire.py` still passes

- [x] 10. Admin changes
  - [x] 10.1 Expose `payment_mode`, `needs_refund` and each payment's
        `provider_account` in admin schemas
  - [x] 10.2 Booking list/edit label, "payment received on inactive booking"
        banner, Cashfree rows in payment history
  - [x] 10.3 Regenerate `openapi.json` and `schema.ts`
  - [x] 10.4 vitest for the banner and labels

- [x] 11. Customer site
  - [x] 11.1 `lib/api.ts` types and `payBooking`
  - [x] 11.2 `lib/cashfree.ts` (lazy SDK load, redirect checkout)
  - [x] 11.3 `BookingWizard.tsx` post-submit flow for gateway and manual
  - [x] 11.4 `BookingStatus.tsx` states, polling, countdown, retry button
  - [x] 11.5 Privacy policy line
  - [x] 11.6 vitest: T31, T32; check the booking page bundle is still under
        150 KB gzipped

- [x] 12. Docs and runbook
  - [x] 12.1 `docs/OPS_RUNBOOK.md`: dashboard setup (keys, webhook URL, domain
        whitelist, Transaction Time Limit), going live, rollback to manual, how
        to refund by hand and void the ledger entry, what to do when a payment
        arrives on an inactive booking
  - [x] 12.2 Update `docs/` architecture notes

- [ ] 13. Sandbox end-to-end (owner + agent, in the Codespace, not the live VPS)
  - [x] 13.1 Run the API and the customer site in the Codespace; forward the API
        port with public visibility and set it as the public API URL setting.
        Each order carries its own `notify_url`, so **no webhook endpoint is
        registered in the dashboard** (avoids duplicate deliveries)
  - [ ] 13.2 Walk through: success, failure then retry, abandon and expiry,
        duplicate webhook (dashboard resend), gateway down fallback
        - Seen live in the sandbox: success, failure then retry, Back then
          Resume payment, and the fallback to manual UPI when Cashfree refused
          an order (the 5-minute expiry bug).
        - Covered by automated tests only (fake gateway): duplicate webhook,
          late payment on an expired booking, closing the tab.
        - Still to run live: abandon one booking for about 27 minutes, then
          `python -m app.jobs.expire_pending` and check it became `expired`;
          Cancel and choose another slot; re-book the same slot after Back.
  - [x] 13.3 Fix whatever the sandbox shows; update the design notes

- [ ] 14. Go live
  - [x] 14.1 Owner: production keys into the server `.env`; whitelist
        `cinematiccelebration.in` and `www` for checkout (no dashboard webhook
        endpoint: orders carry their own `notify_url`)
        - The production key pair was rotated after go-live (the earlier one had
          been shared in chat).
  - [x] 14.2 Set the `main` account to `ENV=production` with the production keys
        and webhook URL `/api/v1/webhooks/cashfree/main`; restart the API
        - Server is on `main`; the expiry cron (`expire_pending`, every minute)
          is installed and logs to `/var/log/cc/expire.log`.
  - [x] 14.3 One small real payment, confirm auto-accept, refund it by hand in
        the dashboard, void the ledger entry
        - Done: a real Rs 500 UPI payment was accepted automatically; refunded in
          Cashfree, payment voided in admin, booking cancelled.
  - [ ] 14.4 Watch the first few days; rollback is mapping the default account to
        `manual` and restarting the API
        - Also look for the first abandoned booking: it should show `expired`
          about 25 minutes after it was made (this closes 13.2).
