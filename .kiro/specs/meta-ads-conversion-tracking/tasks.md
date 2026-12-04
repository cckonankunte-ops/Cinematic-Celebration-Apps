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

## Part 2: server events (Conversions API), not started

- [ ] Encrypted access token (`APP_ENCRYPTION_KEY`), dataset ID, test event code
- [ ] Outbox table `meta_events`, emitter hooks (Lead on booking request,
      BookingConfirmed on accept, Purchase on each positive payment incl. Cashfree),
      delivery job with retries and cron, test-connection
- [ ] Store `_fbp`, `_fbc`, IP and User-Agent with the booking; same event ids as the
      browser so Meta ignores duplicates
- [ ] Tests per requirement 22 (idempotency, concurrency, money, access)

## Part 3: monitoring, not started

- [ ] Overview, event list and detail, retry and bulk retry, audit log, runbook
