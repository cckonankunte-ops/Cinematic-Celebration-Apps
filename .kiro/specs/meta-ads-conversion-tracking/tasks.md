# Tasks: Meta ads conversion tracking

The feature is built in parts. `requirements.md` and `design.md` describe the whole
feature (written before Cashfree payments and lead-crm landed). Where this file and
those differ, this file wins. Branch for part 1: `feat/meta-pixel`.

## Changes since the spec was written

- Migration numbers: the database is at `0028`, so part 1 is `0029` (the spec said
  `0024`). Later parts take the next free numbers.
- Online payments (Cashfree) are live. In part 2, BookingConfirmed and Purchase must
  also come from the automatic accept and the Cashfree payment row in
  `services/payment_gateway.py` (`confirm_paid`), not only from staff-recorded payments.
- Lead-crm already captures utm and fbclid/gclid on every page and stores them with
  leads. Extend that store (`lib/landing.ts`) with first-touch and `_fbp`/`_fbc`
  instead of building a second one.
- `httpx` is now a runtime dependency, so the Meta client in part 2 can use it instead
  of `urllib`.
- Lead means a person gave us their contact: a saved enquiry (homepage or contact
  form), a valid phone at step 1 of the booking page, or a submitted booking request.
  One Lead per person (shared id), so Meta is not told twice. Purchase is the strong
  event: the online advance was paid.

## Part 1: browser pixel (this branch)

- [x] 1. Settings and public config
  - [x] 1.1 `meta_settings` table, migration `0029` (single row, Pixel ID digits only)
  - [x] 1.2 Admin `GET/PATCH /api/v1/admin/meta-tracking/settings` (admin only; "on"
        needs a Pixel ID)
  - [x] 1.3 Public `GET /api/v1/public/meta-tracking/config` (`enabled`, `pixel_id`
        only; cached up to 60 s; off when no row or switched off)
  - [x] 1.4 Tests: access control (staff, receptionist, visitor), validation, public
        config reveals nothing else, DB constraints
- [x] 2. Customer site
  - [x] 2.1 Pixel loader: asks the config, 3 s timeout, loads nothing when off or on
        any failure, one PageView per page load
  - [x] 2.2 Events: ViewContent (plan chosen), Lead (step 1 phone, saved enquiry,
        booking request; shared id), Purchase (paid online, once, only from the
        browser that paid)
  - [x] 2.3 No name, phone, email or booking number sent to Meta
  - [x] 2.4 Tests for the loader, once-only rules, Purchase marker, and each trigger
- [x] 3. Admin screen: **Meta Ads** (admin only): switch, Pixel ID, how to check it
- [x] 4. Privacy policy section; `docs/META_TRACKING.md`
- [ ] 5. Owner: create the pixel in Meta Events Manager, enter its ID in admin, verify
        with Meta Pixel Helper and Test events, verify the domain, set up the ad
- [ ] 6. Deploy: migration `0029` (backup first), then merge; Cloudflare Pages rebuilds

## Part 2: server events (Conversions API)

Specified in `part2-requirements.md` and `part2-design.md`, agreed 4 Dec 2026: Lead
and Purchase only; token in `.env`; one Purchase per booking (`purchase-<booking
token>`); server-owned Lead ids; hashed phone and email. Branch `feat/meta-capi`,
migration `0030`. Each task ends with `ruff`, `pytest`, `eslint` and `vitest` clean.

- [ ] 1. Check before building
  - [x] 1.1 Is `api.cinematiccelebration.in` behind Cloudflare's proxy? No: DNS only
        (grey cloud). Caddy ignores incoming forwarding headers by default and our
        Caddyfile trusts no proxy, so `request.client.host` is the real visitor IP.
        No change needed (design 8)
  - [x] 1.2 Test connection is `GET /v27.0/{pixel_id}?fields=id,name` (Meta's Ad
        Pixel reference lists both fields; reads one record, sends no event). Not
        confirmed in the docs: whether a token from Events Manager has read access.
        If the check reports a permission error, the screen says so and the first
        sent event (task 9) is the real proof (design 7)
- [ ] 2. Configuration and migration `0030`
  - [ ] 2.1 `META_CAPI_ACCESS_TOKEN`, `META_GRAPH_API_VERSION` (v27.0), batch size,
        attempts and timeout in `core/config.py` and `.env.example`
  - [ ] 2.2 `meta_settings.server_enabled`, `test_event_code`; `leads.meta_lead_event_id`;
        tables `meta_contexts` and `meta_events` with their constraints and indexes
  - [ ] 2.3 Tests: constraints (one event per name and id, one context per lead or
        booking); upgrade, downgrade, upgrade
- [ ] 3. Payload builder and safe text (pure)
  - [ ] 3.1 `services/meta_payload.py`: normalise and hash phone and email, allowed
        fields only, `fbc` from the cookie or fbclid, query string removed
  - [ ] 3.2 `safe_text()` removes the token, contact details and long digit runs
  - [ ] 3.3 Tests: hashing (property tests), allowed fields, deterministic, redaction
- [ ] 4. Emitter and hooks
  - [ ] 4.1 `services/meta_tracking.py`: `emit_lead`, `emit_purchase`, savepoint and
        fail-open, off means nothing
  - [ ] 4.2 Lead hooks: step 1 (new lead), enquiry, booking request; return
        `lead_event_id`; save `meta_contexts` with IP and user agent
  - [ ] 4.3 Purchase hooks: `confirm_paid` (accepted, reinstated, recorded, underpaid)
        and staff `record_payment`; nothing on duplicate, needs_refund, void
  - [ ] 4.4 Tests per R11.3 to R11.7, including paid and never returned, and one
        Purchase per booking
- [ ] 5. Meta client and delivery job
  - [ ] 5.1 `integrations/meta_capi.py` (httpx, no redirects, 10 s, classify)
  - [ ] 5.2 `jobs/deliver_meta_events.py`: recover stuck rows, skip too old, claim with
        SKIP LOCKED, send one by one, backoff, housekeeping
  - [ ] 5.3 Tests per R11.8 with a fake client
- [ ] 6. Admin: settings fields, token configured, Test connection, 7-day summary;
      API tests for access and validation; vitest for the screen
- [ ] 7. Customer site: `meta-context.ts`; send `meta` with step 1, enquiry and
      booking; fire the browser Lead only with the returned id; vitest
- [ ] 8. Privacy policy wording (R10.1); `docs/META_TRACKING.md` and runbook (token,
      Test Event Code, cron line, rotation, switch off); cron line in `deploy/cron/`
- [ ] 9. Codespace check with a Test Event Code: browser and server Lead and Purchase
      show in Test events as deduplicated
- [ ] 10. Go live: backup, migrate to `0030`, token in the server `.env`, cron line,
      switch on, clear the Test Event Code, watch deduplication for a few days

## Part 3: monitoring, not started

- [ ] Overview, event list and detail, retry and bulk retry, audit log, runbook
