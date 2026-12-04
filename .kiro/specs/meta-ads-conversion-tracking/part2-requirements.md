# Requirements: Meta ads tracking, part 2 (server-side events)

Status: for review. Nothing is built yet. Part 1 (browser pixel) is live and
verified on 4 Dec 2026: PageView, ViewContent, Lead and Purchase all reach Meta.

This file replaces the server-side parts of `requirements.md` (requirements 1, 6 to
13, 18 to 20 and 22) for part 2. Where they differ, this file wins. Monitoring
screens (event list, retry buttons, audit log) are part 3.

## Introduction

The browser pixel misses some conversions: ad blockers, strict iPhone privacy,
customers who close the tab, and customers who pay and never come back to the
booking page. Part 2 sends the two events that matter for ads, **Lead** and
**Purchase**, from our server to Meta's Conversions API as well. Meta keeps one copy
when the browser and server send the same event, so nothing is counted twice.

Verified against Meta's documentation on 4 Dec 2026 (Conversions API, "Using the
API", "Handling duplicate events", "Server event parameters"):

- Events are posted to `https://graph.facebook.com/{version}/{dataset_id}/events`
  with an access token. The current version is v27.0, supported for at least two
  years.
- Meta keeps the first copy when it receives the same `event_name` and `event_id`
  more than once within 48 hours, from the browser or the server. When both arrive
  within about 5 minutes, it prefers the browser copy. This makes resending safe.
- `event_time` may be up to 7 days in the past. An older event makes Meta reject the
  whole request.
- Events sent with a `test_event_code` are not dropped. They count for ads. The code
  is for checking the setup only and must be removed afterwards.
- Phone and email must be normalised and SHA-256 hashed. IP address, browser user
  agent and the `_fbp` / `_fbc` cookies are sent as they are.

## Decisions taken

- D1. Only **Lead** and **Purchase** are sent from the server. BookingConfirmed is
  not built (Purchase covers what the ads need).
- D2. The dataset ID is the Pixel ID (`1044754388639823`, confirmed in Events Manager).
- D3. **One Purchase per booking** (agreed 4 Dec 2026), sent on the first verified
  payment: a confirmed online payment, or the first payment staff record on a website
  booking. Its value is that payment's amount (normally the advance). Later payments
  on the same booking (for example the balance at the venue) send nothing, so Meta
  never counts one booking as two sales.
- D4. Lead is sent once per person, as in part 1.
- D5. Delivery is a short cron job every minute, like the expiry job. No new
  container, no queue software.
- D6. **Hashed phone and email are sent from the server** (agreed 4 Dec 2026).
  Advanced matching in the browser stays off. Hashing (SHA-256) means the plain number
  and address are never sent. Meta compares the hash with its own users' details, so
  it can link a booking to a person who already has a Meta account with that phone
  or email. The privacy policy says so plainly.
- D7. **The access token lives in the server `.env`, not the database** (agreed 4
  Dec 2026). `tech.md` says all secrets come from environment variables, and the
  Cashfree keys already work this way. Storing it encrypted in the database (the
  original plan) needs a new package and an encryption key that would itself sit in
  `.env`, so it protects nothing more. The admin screen only shows whether a token is
  configured. Changing it means editing `.env` and restarting the API, as for
  Cashfree.
- D8. **The server decides every Lead id.** Each lead has one id, created once and
  stored on the lead. The API returns it to the browser, which fires the pixel Lead
  with that exact id. Any form, on any device, for the same lead then uses the same
  id, and Meta keeps one Lead. The id is random and carries no personal data.

## Glossary

- **Dataset**: Meta's container for events; here the same ID as the pixel.
- **Access_Token**: the Conversions API secret created in Events Manager.
- **Outbox_Event**: a row in `meta_events`, one server event waiting to be sent, or
  already sent.
- **Event_ID**: the id Meta uses to recognise duplicates. It must be identical in
  the browser and server copies of the same event.
- **Website_Booking**: a booking made on the customer site. **Staff_Booking**: one
  created in the admin panel.
- **Verified payment**: a Cashfree payment that `confirm_paid` has checked with
  Cashfree's API and written to the ledger, or a payment recorded by staff.

## Requirements

### R1: Access token kept secret

**User story:** As the owner, I want the Meta access token kept safely, so a leak of
the database, a screen or a log never exposes it.

1. THE access token SHALL be read only from the environment variable
   `META_CAPI_ACCESS_TOKEN` (D7). It SHALL never be stored in the database, sent to
   the browser, or accepted by any API endpoint.
2. THE API SHALL never return the token in any response. The admin screen SHALL show
   only whether a token is configured.
3. THE API SHALL write the token to no log, event row, error message or stored Meta
   response, and SHALL redact it if Meta ever echoes it back.
4. IF the token is missing, THEN THE delivery job SHALL send nothing, change no rows,
   and log one warning per run. Server tracking SHALL refuse to switch on (422).
5. `.env.example` SHALL list `META_CAPI_ACCESS_TOKEN` (empty) with where to create it.
6. THE settings endpoints SHALL be admin-only (401 without login, 403 for staff and
   receptionists).
7. THE token SHALL be sent to Meta only in an HTTPS request to `graph.facebook.com`.
   Redirects SHALL not be followed, so the token can never reach another host.

### R2: Server tracking switch and configuration

1. THE admin screen SHALL add: server tracking on or off, whether a token is
   configured, and an optional Test Event Code. The dataset ID SHALL be the saved
   Pixel ID.
2. Server tracking SHALL be switchable on only when tracking is on, a Pixel ID is
   saved, and a token is stored.
3. WHILE server tracking is off, THE API SHALL create no Outbox_Event and the job
   SHALL send nothing. Existing rows SHALL be kept.
4. WHEN server tracking is switched back on, THE system SHALL NOT send events for
   things that happened while it was off.
5. THE admin screen SHALL offer **Test connection**, which checks the token against
   Meta without sending any customer event, and shows a short safe result.

### R3: Server Lead

1. WHEN a website enquiry (homepage or contact form) is saved, THE API SHALL create
   one Lead Outbox_Event in the same database transaction.
2. WHEN step 1 of the booking page saves a lead for the first time, THE API SHALL
   create one Lead Outbox_Event. Updates to that same lead SHALL create no further
   event.
3. WHEN a website booking request is created, THE API SHALL create a Lead
   Outbox_Event only if its lead does not already have one.
4. A filled honeypot (a bot) SHALL create no event. A rejected request (409, 422,
   429) SHALL create no event.
5. Staff-created leads and bookings SHALL create no Lead.
6. THE server Lead SHALL use the same Event_ID as the browser Lead for the same
   person (R5).
7. A Lead SHALL carry no value. It MAY carry the plan name.

### R4: Server Purchase only for verified money

1. WHEN `confirm_paid` records the first Cashfree payment on a Website_Booking, THE
   API SHALL create one Purchase Outbox_Event in the same transaction, for that
   payment's amount. This applies whether the payment arrived by webhook, by the
   status-page check, or by the expiry job's check.
2. WHEN staff record the first positive payment on a Website_Booking (for example a
   manual UPI advance), THE API SHALL create one Purchase Outbox_Event for that
   payment's amount.
3. A booking SHALL have at most one Purchase. Any later payment (a second online
   payment, a balance recorded by staff), and any repeat of the same payment (webhook
   retry, a second webhook, reconcile), SHALL create no further event.
4. A void or reversal (negative amount), a zero amount, or any payment on a
   Staff_Booking SHALL create no event.
5. A payment that is recorded but flagged for refund (`payment_needs_refund`: late
   payment on an expired or cancelled booking, or a second payment) SHALL create no
   Purchase.
6. A webhook that is not confirmed with Cashfree (503 path), a failed payment, or a
   dropped payment SHALL create no event.
7. THE Purchase value SHALL be the payment amount in rupees (paise / 100), INR. It
   SHALL never be the booking total or the balance.
8. THE Purchase SHALL use the same Event_ID as the browser Purchase, so Meta counts it
   once.
9. IF the first payment is later voided, THEN no new Purchase SHALL be sent for a
   replacement payment (the booking already had its one Purchase).

### R5: Matching event ids (deduplication)

1. Each lead SHALL get one Lead Event_ID (`lead-<random>`) the first time it is
   created from the website, stored on the lead and never changed (D8). Step 1,
   enquiry and booking-request responses SHALL return it as `lead_event_id`, and the
   browser SHALL fire its Lead with exactly that id, or fire none when the response
   has no id. A booking request with no lead (rare: the lead link failed) SHALL use
   `lead-<booking token>`.
2. THE Purchase Event_ID SHALL be `purchase-<booking token>`, the same as the browser
   sends today. There is only one per booking (D3).
3. THE browser and server SHALL build each Event_ID the same way, from values both
   know. No Event_ID SHALL contain a phone number, email address, name or booking
   reference. Tokens are random and opaque.
4. THE database SHALL refuse two Outbox_Events with the same event name and
   Event_ID.
5. Event_IDs SHALL never change when an event is retried.

### R6: Reliable delivery that never blocks a booking

1. Creating an Outbox_Event SHALL never make a booking, enquiry, payment or webhook
   request fail or change its result. A failure to create the event SHALL be logged
   with an error code and nothing else.
2. THE API SHALL make no call to Meta during a customer, staff or webhook request.
3. A delivery job (`python -m app.jobs.deliver_meta_events`) SHALL run every minute
   from cron, claim waiting events without two runs taking the same one, send them,
   and record the result of each event separately.
4. Meta call timeout: at most 10 seconds per request.
5. A network error, timeout, 429 or 5xx SHALL be retried later with growing waits
   (1 minute, then doubling, at most 6 hours), up to 8 attempts. A 4xx other than 429
   SHALL mark the event failed.
6. An event whose `event_time` would be over 7 days old when sent SHALL be marked
   failed and not sent, so it never makes Meta reject a request.
7. A run SHALL take a limited batch (default 20), so memory stays small. An event
   stuck "sending" for over 10 minutes (a crashed run) SHALL return to waiting.
8. Running the job twice SHALL never send an already sent event again.

### R7: What is sent to Meta (privacy)

1. Every event SHALL carry: event name, event time (when it happened), Event_ID,
   `action_source` `website`, and the page address without its query string.
2. `user_data` SHALL contain, when available: phone (country code 91 added, digits
   only, SHA-256), email (trimmed, lower case, SHA-256), external id (SHA-256 of the
   phone), client IP address, browser user agent, `_fbp` and `_fbc`. Empty or invalid
   values SHALL be left out.
3. `custom_data` SHALL contain only: value and currency (Purchase), plan name, and
   `content_type`.
4. Nothing else SHALL be sent: no name, message, notes, coupon, cake text, payment
   method, payment reference, booking reference or branch phone.
5. THE payload SHALL be built when the event is created and stored, so later edits to
   the booking do not change it. THE stored payload SHALL hold only hashed contact
   details.
6. Stored or logged Meta responses SHALL have the token and any contact details
   removed, and be cut to 2,000 characters.
7. THE IP address SHALL be the visitor's real address as seen through Caddy. A
   visitor SHALL NOT be able to set it with their own forwarding header.

### R8: Browser to server details

1. THE customer site SHALL send `_fbp`, `_fbc` (or the `fbclid` it came from) and the
   page address with step 1 leads, enquiries and booking requests. These SHALL be
   optional, and a bad value SHALL be dropped without failing the request.
2. THE customer site SHALL fire the browser Lead only with the `lead_event_id` the
   API returned (R5.1), replacing the ids part 1 makes up in the browser.
3. THE API SHALL save these details (and the request's IP and user agent) with the
   lead or booking, so a Purchase sent days later still has them.
4. Staff bookings SHALL have none of these details and create no events.

### R9: Customers who pay and never return

1. WHEN a customer pays online and never comes back to the booking page, THE server
   SHALL still send one Purchase (from the webhook or the expiry job's check).
2. WHEN that customer returns later, the browser Purchase (if it fires) SHALL carry
   the same Event_ID, so Meta still counts one.
3. THE server Purchase SHALL be created whichever path confirmed the payment first:
   webhook, status-page check, or expiry job.

### R10: Privacy policy and documentation

1. THE privacy policy SHALL say, in plain words, that the server sends Meta the phone
   number and email in hashed (scrambled) form, the IP address and browser details,
   so Meta can match a booking or enquiry to the person's Meta account for measuring
   ads. It SHALL remove the part 1 wording that phone and email are never included.
2. `docs/META_TRACKING.md` SHALL explain how to create the access token, enter it,
   use Test Event Code (and remove it after testing), test the connection, read
   deduplication in Events Manager, rotate the token, and turn server tracking off.
3. THE runbook SHALL cover the new cron line and `META_CAPI_ACCESS_TOKEN` (create,
   set, rotate, remove).

### R12: Keep personal details only as long as needed

1. THE saved IP address and user agent SHALL be cleared 30 days after capture. Event
   payloads already created keep their copy until the event is sent or failed.
2. Sent and failed events SHALL keep only their status, ids and timestamps after 90
   days; their payload SHALL be cleared.

### R11: Tests that must exist

Money, payment and access-control changes require these tests:

1. Token: never in any response, log or stored row; server tracking refuses to switch
   on without it; the job sends nothing and changes nothing without it; a token Meta
   echoes back is redacted.
2. Access: every new admin endpoint is 401 without login and 403 for staff and
   receptionists.
3. Lead: one event per enquiry; one per step 1 lead however many updates; a booking
   request reuses the step 1 lead's event; a honeypot, a 409, a 422 and a staff
   booking create none; same Event_ID as the browser.
4. Purchase from Cashfree: the webhook creates one; the same webhook again, a second
   webhook for the same payment, and a reconcile of it create none; an unconfirmed
   webhook (503) creates none and rolls back; a failed or dropped payment creates
   none; a late payment flagged for refund creates none.
5. **Customer pays and never returns**: a webhook-only payment creates the Purchase
   with no status-page visit; a payment found only by the expiry job's check creates
   it; the Event_ID equals the browser's `purchase-<booking token>`.
6. One Purchase per booking: a staff-recorded first payment on a website booking
   creates one with `purchase-<booking token>`; a balance after an online advance, a
   second online payment, a replacement after a void, a void, a zero amount and any
   staff booking create none.
7. A failure inside event creation never fails the booking, enquiry, payment or
   webhook, and rolls back only its own part.
8. Job: sends waiting events; retries 429, 5xx and network errors with backoff; marks
   other 4xx failed; stops after 8 attempts; skips events over 7 days old; recovers
   stuck rows; two runs never send the same event; running twice sends nothing new;
   off means nothing sent.
9. Payload: hashing and normalising of phone and email; nothing outside the allowed
   list; value is the payment amount; same input gives the same output.
10. Redaction: the token and contact details never appear in a stored response.
