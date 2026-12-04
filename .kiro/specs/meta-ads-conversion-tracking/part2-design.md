# Design: Meta ads tracking, part 2 (server-side events)

Status: for review. Implements `part2-requirements.md`. Branch: `feat/meta-capi`.
Migration: `0030`.

## 1. Shape

```
customer request / webhook / expiry job              cron, every minute
  (booking, enquiry, step 1, confirm_paid,             deliver_meta_events
   staff payment)                                         |
        |  same DB transaction, own savepoint            | claim (SKIP LOCKED)
        v                                                 v
  meta_tracking.emit_*  ->  meta_events (outbox)  ->  integrations/meta_capi.py
        ^                                                 |  HTTPS, 10 s timeout
        | reads                                           v
  meta_settings, meta_contexts                   graph.facebook.com/v27.0/{pixel}/events
```

Four rules carry the design:

1. **Outbox.** Business code only inserts a row. It never calls Meta. A short cron job
   sends rows and retries. A Meta outage cannot slow or fail a booking or payment.
2. **One id per business fact, decided by the server.** The database refuses a
   second row with the same `(event_name, event_id)`. Webhook retries, a second
   webhook, reconcile, the expiry job and an API restart all hit that constraint and
   do nothing.
3. **Purchase is written only where money is verified.** That is `confirm_paid`
   (after Cashfree's own API has confirmed the payment) and `record_payment` (staff).
4. **Fail-open.** Any tracking error rolls back its own savepoint, is logged with an
   error code, and the business request carries on unchanged.

## 2. Data model (migration `0030_add_meta_server_events`)

### `meta_settings` (existing table, new columns)

| Column | Type | Notes |
|---|---|---|
| `server_enabled` | boolean, default false | Server tracking switch |
| `test_event_code` | text null | `^[A-Za-z0-9_-]{1,64}$`; for setup checks only |

No token column (D7).

### `leads` (existing table, new column)

| Column | Type | Notes |
|---|---|---|
| `meta_lead_event_id` | text null, unique | `lead-<32 hex>`, set once, never changed |

### `meta_contexts` (new)

Browser and request details needed to match a person, saved with the lead or the
booking they belong to. One row per lead or per booking.

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | |
| `lead_id` | FK leads, unique, ON DELETE CASCADE, null | |
| `booking_id` | FK bookings, unique, ON DELETE CASCADE, null | |
| `fbp` | text null | `^fb\.\d\.\d+\.\d+$`, max 200 |
| `fbc` | text null | `^fb\.\d\.\d+\..+$`, max 700 |
| `client_ip` | text null | cleared after 30 days |
| `user_agent` | text null, max 500 | cleared after 30 days |
| `source_url` | text null, max 500 | query string and fragment removed |
| `captured_at` | timestamptz | |

CHECK exactly one of `lead_id`, `booking_id` is set. A website booking always gets a
row (even with empty fields): **having a row is what marks a booking as a website
booking**. Staff bookings and bookings from before part 2 have none, so their
payments create no events.

### `meta_events` (new, the outbox)

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | |
| `event_name` | text | CHECK `IN ('Lead','Purchase')` |
| `event_id` | text | |
| `lead_id` | FK leads ON DELETE SET NULL, null | |
| `booking_id` | FK bookings ON DELETE SET NULL, null | |
| `payment_id` | FK payments ON DELETE SET NULL, null | the payment that created the Purchase |
| `status` | text | CHECK `IN ('pending','sending','sent','failed')` |
| `payload` | jsonb null | the exact event sent; hashed contact details only |
| `event_time` | timestamptz | when the thing happened |
| `attempt_count` | int, default 0 | |
| `next_attempt_at` | timestamptz | |
| `claimed_at` | timestamptz null | set while `sending` |
| `sent_at` | timestamptz null | |
| `last_http_status` | int null | |
| `last_error` | text null | safe text, max 2,000 |
| `created_at` | timestamptz | |

Constraints and indexes: `uq_meta_events_name_event_id` on `(event_name, event_id)`;
`ix_meta_events_status_next` on `(status, next_attempt_at)`;
`ix_meta_events_booking_id`. The unique constraint is the core duplicate guard.

## 3. Event ids

| Event | Id | Who uses it |
|---|---|---|
| Lead | `lead-<32 hex>` from `leads.meta_lead_event_id` | server event, and returned to the browser |
| Lead, booking with no lead | `lead-<booking public token>` | server, and returned to the browser |
| Purchase | `purchase-<booking public token>` | server; the browser already sends this |

**One Purchase per booking (D3).** The Purchase id depends only on the booking, so
the outbox unique constraint itself allows one Purchase per booking. The first
verified payment inserts it, and every later payment, repeat or reconcile hits the
constraint and does nothing. No "is this the first payment?" query is needed, and
there is no race between two payments arriving at once. The browser value is the
amount paid so far on its page, and the server value is the first payment's amount.
For a single advance they are the same. Meta keeps whichever arrives first.

## 4. Hooks

All hooks call `meta_tracking.emit_lead(...)` or `emit_purchase(...)` inside the
existing transaction, before its commit, and each runs in `with db.begin_nested()`
inside `try/except Exception`. They read `meta_settings` first and return at once
when server tracking is off.

| Where | When | What |
|---|---|---|
| `leads.capture_website_lead` | new lead created at step 1 | set `meta_lead_event_id`, save `meta_contexts`, emit Lead |
| `leads.capture_website_lead` | existing lead updated | save context if empty; no new event; return the same id |
| `leads._store_enquiry` (homepage, contact form) | lead created or matched | if the lead has no id yet, set it and emit Lead; return the id |
| `leads.create_enquiry_lead` | honeypot filled | nothing (already returns early) |
| `booking.create_customer_booking` | booking committed | always save the booking's `meta_contexts` row; after `link_public_booking`, if the linked lead has no id, set it and emit Lead; if there is no lead, emit Lead `lead-<booking token>` |
| `payment_gateway.confirm_paid` | outcome `accepted`, `reinstated`, `recorded` or `underpaid` | emit Purchase `purchase-<booking token>` for that payment (a no-op if the booking already has one) |
| `payment_gateway.confirm_paid` | outcome `duplicate` or `needs_refund` | nothing |
| `payments.record_payment` (staff) | amount > 0 on a booking that has a `meta_contexts` row | emit Purchase `purchase-<booking token>` (a no-op if the booking already has one, for example the online advance) |
| `payments.void_payment` | reversal | nothing |
| `create_admin_booking`, admin leads | always | nothing (no context row) |

Why `confirm_paid` covers "paid and never returned": it is the only place a Cashfree
payment reaches the ledger, and it runs on all three paths. Those are the webhook,
the status-page refresh, and the expiry job's `reconcile_before_expiry`. Whichever
comes first inserts the Purchase. The others get `duplicate` from the existing
ledger guard, and the outbox unique constraint backs that up. A webhook that
Cashfree does not confirm raises `GatewayUnavailableError` before `confirm_paid`
runs. The whole transaction rolls back, so no event exists.

A Lead or Purchase hook that fails is logged as `meta_emit_failed` with
`event_name`, `booking_reference` (or lead id) and the exception class name. The
booking, enquiry, payment or webhook still succeeds with the same response.

## 5. Payload (pure function `services/meta_payload.py`)

```python
build_event(PayloadInput) -> dict   # no I/O, no clock, deterministic
```

```json
{
  "event_name": "Purchase",
  "event_time": 1796371200,
  "event_id": "purchase-k3Jx9Qm2Lp7Zt1Rv",
  "action_source": "website",
  "event_source_url": "https://cinematiccelebration.in/book",
  "user_data": {
    "ph": ["<sha256 of 91XXXXXXXXXX>"],
    "em": ["<sha256 of lower-case email>"],
    "external_id": ["<sha256 of 91XXXXXXXXXX>"],
    "client_ip_address": "…",
    "client_user_agent": "…",
    "fbp": "fb.1.…",
    "fbc": "fb.1.…"
  },
  "custom_data": {
    "value": 500.0,
    "currency": "INR",
    "content_name": "Show",
    "content_type": "product"
  }
}
```

- Phone: digits only; a 10-digit Indian mobile gets `91` in front; anything else is
  left out. Email: trimmed, lower case, one `@`, otherwise left out. Hashes are
  lower-case hex SHA-256 (`hashlib`).
- Lead has no `value` or `currency`. Purchase `value` is `payment.amount_paise / 100`.
- `event_time`: Lead is when the lead was created. Purchase is
  `payment.received_at` (Cashfree's completion time for online payments).
- `fbc`: the saved `_fbc` cookie, else built from the saved `fbclid` as
  `fb.1.<first seen ms>.<fbclid>`, else left out.
- The input type has no fields for name, message, notes, coupon, cake text, payment
  method or reference, so they cannot leak in.
- Stored as `meta_events.payload` at creation, so later edits to the booking do not
  change it.

## 6. Delivery job (`jobs/deliver_meta_events.py`, `services/meta_delivery.py`)

Each run:

1. Return any row `sending` with `claimed_at` older than 10 minutes to `pending`
   (crashed run). The attempt count and id are unchanged.
2. Stop, sending nothing, when server tracking is off, no Pixel ID is saved, or
   `META_CAPI_ACCESS_TOKEN` is empty. One warning is logged.
3. Mark `failed` (reason `too_old`) every pending row whose `event_time` is over 6
   days 20 hours old, so it can never make Meta reject a request (the limit is 7
   days).
4. Claim up to `META_BATCH_SIZE` (20) rows: `pending` with `next_attempt_at <= now`,
   `FOR UPDATE SKIP LOCKED`, then set them `sending` with `claimed_at = now` and
   commit. Two runs can never take the same row.
5. Send each row on its own (one event per request, so one bad event never blocks
   others). No database transaction is open during the call.
6. Save each result in its own transaction, guarded by
   `WHERE id = :id AND status = 'sending' AND claimed_at = :claimed_at`:

| Meta answer | Result |
|---|---|
| 2xx | `sent`, `sent_at` set |
| timeout, network error, 408, 429, 5xx | back to `pending`, `next_attempt_at = now + min(6 h, 60 s x 2^(attempts-1))`; `failed` after 8 attempts |
| other 4xx | `failed` (bad token or bad event: fix, then a later part offers retry) |

7. Housekeeping, once a day by time check: clear `client_ip` and `user_agent` older
   than 30 days in `meta_contexts`, and clear `payload` of sent and failed rows older
   than 90 days.

Logs (JSON): `event_name`, `event_id`, `status`, `attempt_count`, `http_status`, and a
run summary. No token, IP, user agent, phone or email.

Cron line, added next to `expire_pending` (same pattern as the droplet crontab):

```
* * * * * cd /home/deploy/Cinematic-Celebration-Apps/deploy && /usr/bin/docker compose --env-file ../.env exec -T api python -m app.jobs.deliver_meta_events >> /var/log/cc/meta.log 2>&1
```

Memory: a short process inside the existing API container, one batch in memory. No
new container, no idle cost.

## 7. Meta client (`integrations/meta_capi.py`)

- Uses `httpx` (already a runtime dependency since Cashfree). No new package.
- `POST https://graph.facebook.com/{version}/{pixel_id}/events` with
  `{"data": [event], "access_token": token}` in the HTTPS body, plus
  `test_event_code` only when one is saved. The version comes from
  `META_GRAPH_API_VERSION` (default `v27.0`). The host is a constant. The pixel id is
  checked against `^\d{1,32}$` and the version against `^v\d+\.\d+$` before building
  the URL.
- `follow_redirects=False`, timeout 10 s.
- Test connection: `GET https://graph.facebook.com/{version}/{pixel_id}?fields=id,name`
  with the token. It proves the token can read the dataset and sends no event. To be
  confirmed against Meta's docs when building; only this method changes if Meta wants
  a different check.
- Results are classified by one pure function (`classify(status, exception)`) so it
  can be tested on its own.
- Every text from Meta goes through `safe_text()` before it is stored or logged. It
  removes the token, `access_token=…` patterns, email addresses and digit runs of 10
  or more, and cuts to 2,000 characters.

## 8. API changes

Admin (`routers/admin/meta_tracking.py`, already admin-only at router level):

| Endpoint | Change |
|---|---|
| `GET /settings` | adds `server_enabled`, `test_event_code`, `token_configured` (bool) |
| `PATCH /settings` | accepts `server_enabled`, `test_event_code`; `server_enabled=true` needs tracking on, a Pixel ID and a configured token (else 422) |
| `POST /test-connection` | new; returns `{ok, message}` with safe text |
| `GET /summary` | new; counts by status for the last 7 days, last sent and last failed time (a small part of part 3's overview, so you can see it working) |

Public:

| Endpoint | Change |
|---|---|
| `POST /public/leads` (step 1) | accepts optional `meta: {fbp, fbc, source_url}`; response adds `lead_event_id` |
| `POST /public/enquiries` | accepts optional `meta`; response adds `lead_event_id` (null for a honeypot) |
| `POST /public/bookings` | accepts optional `meta`; response adds `lead_event_id` |

`meta` is parsed leniently: a bad or oversized value is dropped and the request still
succeeds. The client IP comes from `request.client.host` and the user agent from the
`User-Agent` header, passed from the router to the service. The code never reads
`X-Forwarded-For` itself.

`lead_event_id` is a deliberate small exception to lead-crm's rule that public lead
responses carry no lead data. It is a random id with no personal data in it.

**Visitor IP (checked 4 Dec 2026):** `api.cinematiccelebration.in` is DNS only (grey
cloud, Cloudflare proxy off), so visitors connect directly to Caddy on the droplet
(142.93.208.192). Caddy's documentation says its proxy ignores any incoming
`X-Forwarded-*` values unless the sender is in `trusted_proxies` (to prevent
spoofing), and sets `X-Forwarded-For` from the real connection. Our Caddyfile sets no
`trusted_proxies`. The API port is not published (only Caddy reaches it), so
uvicorn's `--forwarded-allow-ips "*"` reads only Caddy's value. Result:
`request.client.host` is the real visitor IP and cannot be faked by the visitor. No
change is needed, and `CF-Connecting-IP` is never read.

If the `api` record is ever switched to proxied (orange cloud), this must be revisited
before sending IPs: Caddy would then see Cloudflare's addresses and need
`trusted_proxies` limited to Cloudflare's published ranges. `docs/META_TRACKING.md`
records this.

## 9. Customer site

- `lib/tracking/meta-context.ts`: reads the `_fbp` and `_fbc` cookies, falls back to the
  stored `fbclid` (already captured by `lib/landing.ts`), and the page address without
  its query string. Never throws.
- Step 1 lead, enquiry form and booking request send `meta` with their request.
- `trackLead` uses the `lead_event_id` from the response instead of ids made in the
  browser. With no id in the response it fires nothing. Purchase is unchanged
  (`purchase-<booking token>`).
- No new npm package. The booking page stays far under the 150 KB budget.

## 10. Admin screen

On the existing **Meta Ads** page, add a "Server events" section:
- whether a token is configured (with the `.env` line to add if not);
- a switch, enabled only when the token is configured;
- the Test Event Code field (with a reminder to clear it after testing);
- a **Test connection** button;
- the 7-day summary (sent, waiting, failed).

All validated with react-hook-form and zod, matching the API.

## 11. Configuration

`core/config.py` and `.env.example`:

| Variable | Default | Meaning |
|---|---|---|
| `META_CAPI_ACCESS_TOKEN` | empty | the Conversions API token (secret) |
| `META_GRAPH_API_VERSION` | `v27.0` | checked 4 Dec 2026 |
| `META_BATCH_SIZE` | 20 | events per job run |
| `META_MAX_ATTEMPTS` | 8 | then `failed` |
| `META_REQUEST_TIMEOUT_SECONDS` | 10 | capped at 10 |

## 12. Error handling

| Situation | Behaviour |
|---|---|
| Emitting fails (any exception) | savepoint rolls back, `meta_emit_failed` logged, request unchanged |
| Server tracking off | no rows created, job sends nothing |
| Token missing | switch refuses (422), job logs one warning and sends nothing |
| Meta down or slow | rows wait and retry; bookings unaffected |
| Bad token (Meta 4xx) | rows `failed`; the summary shows failures; fix the token and switch on again |
| Duplicate webhook or reconcile | `confirm_paid` returns `duplicate`, no emit; unique constraint as backup |
| Event about to pass 7 days | `failed` with `too_old`, never sent |
| Two job runs at once | `SKIP LOCKED`; each row sent by one run |
| Job crashes mid-send | row back to `pending` after 10 minutes; Meta drops the repeat by id |

## 13. Tests (map to R11)

API, real Postgres, a fake Meta client injected through `get_meta_client()`:

- `test_meta_settings_server.py`: token never in responses, logs or rows; switch
  refuses without a token, Pixel ID or tracking on; admin-only (401, 403 for staff and
  receptionist); test connection uses the fake and returns safe text.
- `test_meta_lead_events.py`: one Lead per enquiry; step 1 creates one and updates
  create none; the same id is returned to every form for the same lead; a booking
  request reuses it; honeypot, 409, 422, 429 and staff bookings create none; off
  creates none; a forced emit failure still saves the enquiry and booking.
- `test_meta_purchase_events.py`:
  - a webhook creates one Purchase with `purchase-<booking token>`;
  - the same webhook again, a second webhook for the same payment, and a reconcile
    of it create none;
  - an unconfirmed webhook (503) creates none and rolls back;
  - failed and dropped payments create none;
  - a late payment flagged for refund creates none;
  - one Purchase per booking: a second Cashfree payment, a balance recorded by staff
    after the advance, and a replacement after a void create none;
  - a staff-recorded first payment on a website booking (manual UPI) creates one with
    `purchase-<booking token>`, while a void, a zero amount and a staff booking create
    none;
  - two payments confirmed at the same moment still create exactly one;
  - a forced emit failure still records the payment and accepts the booking.
- **Paid and never returned:** in `test_meta_purchase_events.py`, the webhook alone
  (no status call) creates the Purchase. A payment found only by
  `reconcile_before_expiry` creates it too. The id equals the browser's. A later
  status-page refresh creates no second row.
- `test_meta_delivery.py`:
  - sends pending rows;
  - 429, 5xx, timeout and network errors retry with the backoff;
  - other 4xx marks the row failed;
  - stops after 8 attempts;
  - marks old events `too_old` without sending;
  - recovers stuck rows;
  - concurrent runs never send the same row;
  - a second run sends nothing new;
  - off and missing token send nothing;
  - housekeeping clears IP, user agent and old payloads.
- `tests/unit/test_meta_payload.py`: phone and email normalising and hashing
  (property tests); only allowed fields; value is the payment amount; deterministic;
  `safe_text` removes the token and contact details.

Web (Vitest): `meta-context` reads cookies and falls back to fbclid; the browser Lead
fires only with the returned id; none when the id is null; `meta` is sent with each
request.

Admin (Vitest): the server section shows the token state; the switch is disabled
without a token; Test connection shows the result; the Test Event Code is
validated.

## 14. Rollout

1. Deploy with server tracking off: backup, migrate to `0030`, restart. No customer
   change, and the browser pixel keeps working.
2. Create the token in Events Manager (dataset **Settings**, Conversions API, Generate
   access token). Add `META_CAPI_ACCESS_TOKEN=…` to the server `.env` on the server
   only, then recreate the API container.
3. Install the cron line. In admin, enter the Test Event Code from Events Manager
   **Test events**, press **Test connection**, switch server events on, and make a test
   enquiry. It should show in Test events as both Browser and Server, deduplicated.
4. Clear the Test Event Code. Watch the summary and Events Manager deduplication for
   a few days.

Rollback: switch server events off in admin (immediate, nothing sent). Code rollback
is the noted commit. Migration `0030` only adds columns and tables, so old code runs
on it.

## 15. Decisions (agreed 4 Dec 2026)

1. The token lives in the server `.env` (D7).
2. One Purchase per booking, on the first verified payment, valued at that payment
   (D3). A balance paid at the venue sends nothing. If you later want Meta to report
   the booking's full value, the change is to send the booking total in that same
   single Purchase.
3. Hashed phone and email are sent from the server (D6), and the privacy policy says
   so.

Accepted side effect: with server-owned Lead ids, a returning visitor who uses a
different form counts as the same Lead. That is the intended fix, and Lead numbers
will be slightly lower than with part 1 alone.
