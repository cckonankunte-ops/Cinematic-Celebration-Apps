# Requirements Document

## Introduction

Cinematic Celebration runs Meta (Facebook/Instagram) ads to drive theater booking enquiries. Today there is no tracking, so ad spend cannot be tied to enquiries, confirmed bookings, or money received. This feature adds Meta Pixel (browser) and Meta Conversions API (server) tracking, a durable outbox with a cron-driven delivery job, first-touch and last-touch attribution capture, and an admin-only configuration and monitoring area.

Event model:

| Event | Browser | Server | Trigger |
|---|---|---|---|
| PageView | Yes | No | Page load on the customer site |
| ViewContent | Yes | No | Plan/package page view |
| Lead | Yes | Yes (shared event_id) | Website enquiry successfully saved |
| BookingConfirmed (custom) | No | Yes | A website-originated booking is genuinely confirmed (`accepted`) for the first time |
| Purchase | No | Yes | A staff-recorded, positive payment on a website-originated booking |

Assumptions:

- A1. "Enquiry" is the `pending` booking created by `POST /api/v1/public/bookings`. "Confirmed" is status `accepted`.
- A2. Phase 1 has no payment gateway. `Purchase` hooks into staff-recorded ledger payments. A future gateway reuses the same emitter.
- A3. Meta HTTP calls use the Python standard library or an HTTP client already in the project dependencies. No new dependency is added unless justified in the design.
- A4. The delivery job runs every minute via cron or a systemd timer. No in-process scheduler, Redis, or Celery is used.
- A5. When the integration is disabled, new events are **not created** (no outbox rows). Justification: skipped rows would accumulate with no consumer, would be misleading in monitoring, and could not be sent safely later because their business context may be stale. Existing records are preserved.
- A6. Retry defaults: maximum 8 attempts, exponential backoff starting at 1 minute and doubling per attempt with a 6-hour cap, stale `processing` timeout of 10 minutes. All three are configurable by environment variable.
- A7. The default Graph API version is a configurable value (design to pick the current stable version from Meta's official documentation at implementation time).

### Non-Goals

- No Click-to-WhatsApp tracking.
- No Instant Forms or Lead Ads webhooks.
- No payment gateway integration. No gateway-originated Purchase events.
- No consent banner or consent management flow.
- No changes to pricing, booking, slot availability, or payment rules.
- No events for staff-created bookings.
- No changes to `Old_Application/`.

## Glossary

- **Tracking_System**: The combination of the API, delivery job, admin panel, and customer site that implement Meta tracking.
- **API**: The FastAPI backend in `apps/api`.
- **Admin_Panel**: The React admin app in `apps/admin`.
- **Customer_Site**: The Astro static site with React islands in `apps/web`.
- **Pixel_Loader**: The Customer_Site code that loads the Meta Pixel script and fires browser events.
- **Meta_Settings**: The single persisted configuration record for the integration.
- **Access_Token**: The Meta Conversions API access token.
- **Token_Cipher**: The API component that encrypts and decrypts the Access_Token using `APP_ENCRYPTION_KEY`.
- **Event_Emitter**: The service-layer function that creates Outbox_Events for business changes.
- **Outbox_Event**: A row in the `meta_events` table representing one server-side Meta event to deliver.
- **Delivery_Job**: The CLI module `python -m app.jobs.deliver_meta_events`.
- **Meta_Client**: The integration module in `integrations/` that calls the Meta Graph API.
- **Payload_Builder**: The whitelist-based function that builds the Meta event payload.
- **Event_ID**: The stable identifier used by Meta for deduplication. It is unique per `(event_name, event_id)`.
- **Website_Booking**: A booking created through the public enquiry endpoint.
- **Staff_Booking**: A booking created by staff in the Admin_Panel.
- **Attribution_Record**: Stored data for a booking: fbclid, `_fbp`, `_fbc`, utm_* parameters, landing URL, referrer, and timestamps, for first touch and last touch.
- **Touch_Store**: The Customer_Site browser storage that holds first-touch and last-touch attribution.
- **Admin_User**: An authenticated user with the `admin` role.
- **Staff_User**: An authenticated user with the `staff` role.
- **Status**: Outbox_Event status, one of `pending`, `processing`, `sent`, `failed`.
- **Exhausted**: An Outbox_Event with Status `failed` whose attempt count has reached the configured maximum.
- **Eligible_Event**: An Outbox_Event with Status `failed` or `pending` that is not currently `processing` and is not already `sent`.
- **Test_Event_Code**: The optional Meta code that routes server events to the Meta Test Events tool.
- **Safe_Response**: A Meta response or error text with tokens, secrets, and user data removed and truncated to 2,000 characters.

## Requirements

### Requirement 1: Configuration storage and token security

**User Story:** As an admin, I want to store the Meta Pixel ID and access token securely, so that tracking works without exposing secrets.

#### Acceptance Criteria

1. THE API SHALL persist Meta_Settings containing: enabled flag, pixel ID, dataset ID, Graph API version, Test_Event_Code, browser-tracking flag, server-tracking flag, and the encrypted Access_Token.
2. THE Token_Cipher SHALL encrypt the Access_Token with a key derived from the environment variable `APP_ENCRYPTION_KEY` before the Access_Token is written to the database.
3. THE Tracking_System SHALL list `APP_ENCRYPTION_KEY` in `.env.example` with a placeholder value and a generation hint.
4. IF `APP_ENCRYPTION_KEY` is missing or invalid, THEN THE API SHALL reject saving an Access_Token with a `422` error and SHALL keep the existing stored token unchanged.
5. IF the stored Access_Token cannot be decrypted, THEN THE Delivery_Job SHALL leave Outbox_Events unchanged, log an error code without the token, and exit with a non-zero status.
6. THE API SHALL return the Access_Token in no response body, including admin responses, public responses, error responses, and OpenAPI examples.
7. WHEN Meta_Settings are read through the admin API, THE API SHALL return a boolean `access_token_set` and a masked hint of at most the last 4 characters instead of the token.
8. WHEN an Admin_User submits a new Access_Token, THE API SHALL replace the stored encrypted token.
9. WHEN an Admin_User saves Meta_Settings without an Access_Token value, THE API SHALL keep the existing stored token.
10. THE API SHALL write no Access_Token, decrypted or encrypted, to logs, booking_events, Outbox_Event rows, error messages, or Safe_Response values.
11. THE Customer_Site SHALL receive no Access_Token in any API response, HTML, or JavaScript bundle.

### Requirement 2: Admin-only access control

**User Story:** As an owner, I want only admins to see and change Meta tracking, so that staff cannot alter ad tracking or reach the token.

#### Acceptance Criteria

1. THE API SHALL protect every endpoint under `/api/v1/admin/meta-tracking/` with `require_role("admin")` applied at router level.
2. IF a request without a valid session reaches a Meta tracking admin endpoint, THEN THE API SHALL return `401`.
3. IF a Staff_User calls a Meta tracking admin endpoint, THEN THE API SHALL return `403`.
4. WHILE the signed-in user is not an Admin_User, THE Admin_Panel SHALL hide the Settings → Marketing & Integrations → Meta Ads Tracking navigation entry.
5. IF a non-admin user opens the Meta Ads Tracking route directly, THEN THE Admin_Panel SHALL redirect to the default page.

### Requirement 3: Public tracking configuration endpoint

**User Story:** As a visitor-facing site, I want to know whether tracking is on and which pixel to load, so that the browser pixel loads only when configured.

#### Acceptance Criteria

1. THE API SHALL expose `GET /api/v1/public/meta-tracking/config` as an explicit public allowlisted route.
2. THE API SHALL return exactly the fields `enabled` and `pixel_id` from that endpoint.
3. WHILE the integration enabled flag is off, THE API SHALL return `enabled` as `false` and `pixel_id` as `null`.
4. WHILE the browser-tracking flag is off, THE API SHALL return `enabled` as `false` and `pixel_id` as `null`.
5. WHILE the integration is enabled, the browser-tracking flag is on, and a pixel ID is saved, THE API SHALL return `enabled` as `true` and the pixel ID.
6. THE API SHALL return `Cache-Control` headers that allow caching for no more than 60 seconds on that endpoint.

### Requirement 4: Browser Pixel loading, PageView, and ViewContent

**User Story:** As a marketer, I want the pixel to load once and report page and plan views, so that Meta can build audiences and measure funnel steps.

#### Acceptance Criteria

1. WHEN a Customer_Site page loads, THE Pixel_Loader SHALL request the public tracking config.
2. WHILE the public config reports `enabled` as `false`, THE Pixel_Loader SHALL load no Meta script and SHALL fire no browser event.
3. WHILE the public config reports `enabled` as `true`, THE Pixel_Loader SHALL load the Meta Pixel script once per page load and initialise it with the configured pixel ID.
4. WHEN the Pixel_Loader initialises, THE Pixel_Loader SHALL fire exactly one PageView per page load.
5. WHEN a plan or package page is viewed, THE Pixel_Loader SHALL fire one ViewContent event with `content_name` set to the plan name and `content_category` set to the plan category.
6. IF the config request fails or times out after 3 seconds, THEN THE Pixel_Loader SHALL load no Meta script and SHALL let the page render normally.
7. IF the Meta script fails to load, THEN THE Customer_Site SHALL continue to work and the booking flow SHALL remain usable.
8. THE Customer_Site SHALL keep the booking page JavaScript bundle at or below 150 KB gzipped excluding the externally loaded Meta script.
9. THE Pixel_Loader SHALL place no phone number, email address, name, or booking reference in any URL or browser event parameter other than the Lead `eventID`.

### Requirement 5: Attribution capture in the browser

**User Story:** As a marketer, I want to know which ad brought a customer, so that I can compare campaigns by enquiries and revenue.

#### Acceptance Criteria

1. WHEN a Customer_Site page loads with any of `fbclid` or `utm_source`, `utm_medium`, `utm_campaign`, `utm_content`, `utm_term` in the query string, THE Touch_Store SHALL record those values with the landing URL (without query-string PII), the document referrer, and a timestamp.
2. WHEN the Touch_Store holds no first-touch record and a page loads, THE Touch_Store SHALL save a first-touch record.
3. THE Touch_Store SHALL NOT overwrite the first-touch record once it exists.
4. WHEN a page loads with `fbclid` or any utm_* parameter, THE Touch_Store SHALL save or replace the last-touch record.
5. WHEN `fbclid` is present and the `_fbc` cookie is absent, THE Touch_Store SHALL derive `_fbc` in Meta format `fb.1.<timestamp_ms>.<fbclid>`, using the original first-seen timestamp for that fbclid.
6. WHEN the `_fbp` cookie exists, THE Touch_Store SHALL record its value in both touch records that are written during that page load.
7. WHILE the integration is disabled, THE Customer_Site SHALL still capture attribution in the Touch_Store without loading any Meta script.
8. IF browser storage is unavailable, THEN THE Customer_Site SHALL continue to work without attribution.
9. THE Touch_Store SHALL store no phone number, email address, or name.

### Requirement 6: Lead event on saved enquiry

**User Story:** As a marketer, I want a Lead reported only when an enquiry is actually saved, so that Lead counts match real enquiries.

#### Acceptance Criteria

1. WHEN the public enquiry endpoint successfully commits a Website_Booking, THE API SHALL return an `event_id` for the Lead in the response.
2. WHEN the Customer_Site receives a successful enquiry response and the public config is enabled, THE Pixel_Loader SHALL fire one browser Lead with `eventID` equal to the returned `event_id`.
3. IF the enquiry request fails with any `4xx` or `5xx` response, THEN THE Customer_Site SHALL fire no Lead.
4. IF the enquiry fails with `409` "Slot not available", THEN THE API SHALL create no Outbox_Event.
5. WHEN a Website_Booking is committed and the integration is enabled with server tracking on, THE Event_Emitter SHALL create one Lead Outbox_Event with Event_ID `lead-{booking_id}` in the same database transaction as the booking.
6. WHEN the Customer_Site re-renders or the browser page is refreshed after a successful enquiry, THE Pixel_Loader SHALL fire no second Lead for the same `event_id`.
7. IF the Outbox_Event insert fails, THEN THE API SHALL still commit the booking and return success, and SHALL log an error code with no PII.
8. THE API SHALL return only the Lead `event_id` and no booking totals for tracking, and the Customer_Site SHALL send no client-calculated totals to Meta.
9. THE Lead event value SHALL be omitted, and the Lead SHALL carry `content_name` of the plan name and `content_category` of the plan category.

### Requirement 7: Attribution and request context persisted with the enquiry

**User Story:** As an admin, I want the ad source saved against each booking, so that I can see where bookings came from.

#### Acceptance Criteria

1. THE public enquiry request schema SHALL accept optional first-touch and last-touch attribution objects, `fbp`, and `fbc`, validated by Pydantic with maximum field lengths.
2. WHEN a Website_Booking is created, THE API SHALL persist the Attribution_Record against the booking in the same transaction.
3. WHEN a Website_Booking is created, THE API SHALL persist the request client IP address and User-Agent for later use as `client_ip_address` and `client_user_agent`.
4. IF the attribution payload is malformed or exceeds length limits, THEN THE API SHALL discard the attribution payload and still create the booking.
5. THE API SHALL persist attribution and request context for Website_Bookings regardless of whether the integration is enabled.
6. WHEN an Admin_User views a booking, THE Admin_Panel SHALL display first-touch and last-touch source summary (utm_source, utm_medium, utm_campaign, landing URL) and whether fbclid was present.
7. THE API SHALL read the client IP address from the trusted proxy header configured for Caddy and SHALL NOT trust client-supplied forwarding headers from untrusted sources.
8. THE API SHALL leave attribution fields empty for Staff_Bookings.

### Requirement 8: BookingConfirmed server event

**User Story:** As a marketer, I want a conversion event when a website booking is truly confirmed, so that Meta optimises for real bookings.

#### Acceptance Criteria

1. WHEN a Website_Booking transitions to `accepted` for the first time, THE Event_Emitter SHALL create one BookingConfirmed Outbox_Event with Event_ID `confirmed-{booking_id}` in the same transaction as the status change.
2. THE BookingConfirmed event SHALL carry `value` equal to the booking total in paise divided by 100, `currency` equal to `INR`, and `content_name` equal to the plan name.
3. WHEN a Website_Booking is re-accepted after rejection, expiry, cancellation, or reinstatement, THE Event_Emitter SHALL create no further BookingConfirmed Outbox_Event.
4. WHEN a Staff_Booking is accepted, THE Event_Emitter SHALL create no Outbox_Event.
5. WHEN a Website_Booking moves to `pending`, `rejected`, `expired`, or `cancelled`, THE Event_Emitter SHALL create no BookingConfirmed Outbox_Event.
6. IF `accept_booking` fails because the recorded advance is below the plan advance and no admin override is given, THEN THE Event_Emitter SHALL create no Outbox_Event.
7. WHEN an Admin_User accepts a booking by admin override, THE Event_Emitter SHALL create the BookingConfirmed Outbox_Event the same way as a standard accept.
8. WHEN staff edit a Website_Booking and the edit transitions the status to `accepted` for the first time, THE Event_Emitter SHALL create the BookingConfirmed Outbox_Event.
9. THE Event_Emitter SHALL read the booking total from the server-computed booking record and SHALL NOT accept any client-supplied value.
10. WHEN the Delivery_Job sends BookingConfirmed, THE Payload_Builder SHALL use the booking total recorded when the Outbox_Event was created, so later booking edits do not alter a pending event.

### Requirement 9: Purchase server event

**User Story:** As a marketer, I want Purchase to reflect actual money received, so that ad revenue reporting is truthful.

#### Acceptance Criteria

1. WHEN staff record a payment with a positive `amount_paise` on a Website_Booking, THE Event_Emitter SHALL create one Purchase Outbox_Event with Event_ID `purchase-{payment_id}` in the same transaction as the payment row.
2. THE Purchase event SHALL carry `value` equal to that payment's `amount_paise` divided by 100 and `currency` equal to `INR`.
3. THE Purchase event SHALL carry no value derived from the booking total or the outstanding balance.
4. WHEN staff record a reversal or void row with a negative `amount_paise`, THE Event_Emitter SHALL create no Outbox_Event.
5. WHEN a payment is recorded on a Staff_Booking, THE Event_Emitter SHALL create no Outbox_Event.
6. WHEN a payment row is recorded with zero amount, THE Event_Emitter SHALL create no Outbox_Event.
7. WHEN a Website_Booking receives two separate payments, THE Event_Emitter SHALL create two Purchase Outbox_Events, one per payment_id, each with its own amount.
8. WHEN the same payment-recording request is retried and the API de-duplicates it to the existing payment row, THE Event_Emitter SHALL create no second Outbox_Event.
9. THE Purchase event SHALL carry `content_name` equal to the plan name.
10. WHEN a payment is recorded on a Website_Booking with status `pending`, THE Event_Emitter SHALL create the Purchase Outbox_Event, because the money was actually received.
11. THE Event_Emitter SHALL hook into the payment-recording service function in a way that a future gateway-created payment row reuses the same emitter.

### Requirement 10: Deduplication and idempotency

**User Story:** As a marketer, I want each business event counted once, so that reports are not inflated by refreshes, retries, or restarts.

#### Acceptance Criteria

1. THE database SHALL enforce a unique constraint named `uq_meta_events_event_name_event_id` on `(event_name, event_id)`.
2. WHEN the Event_Emitter attempts to create an Outbox_Event that violates the unique constraint, THE Event_Emitter SHALL treat the attempt as a no-op without raising an error to the caller.
3. THE Tracking_System SHALL use the same Event_ID for the browser Lead and the server Lead.
4. THE Tracking_System SHALL derive Event_IDs only from business entities: `lead-{booking_id}`, `confirmed-{booking_id}`, `purchase-{payment_id}`.
5. WHEN an Admin_User retries an Outbox_Event, THE API SHALL resend with the same Event_ID and SHALL create no new row.
6. WHEN two Delivery_Job workers run at the same time, THE Delivery_Job SHALL deliver each Outbox_Event at most once concurrently by claiming rows with `SELECT ... FOR UPDATE SKIP LOCKED`.
7. WHEN the API restarts, THE Tracking_System SHALL create no duplicate Outbox_Event for any existing business entity.
8. THE Tracking_System SHALL send the Event_ID as Meta `event_id` in every server event.

### Requirement 11: Outbox persistence

**User Story:** As an admin, I want tracking events saved reliably before they are sent, so that a Meta outage never loses events or blocks bookings.

#### Acceptance Criteria

1. THE API SHALL store Outbox_Events in a table `meta_events` created by an Alembic migration that follows revision `0023`.
2. THE `meta_events` table SHALL store: id, event_name, event_id, booking_id (nullable foreign key with explicit `ON DELETE` behavior), payment_id (nullable foreign key with explicit `ON DELETE` behavior), source, status (CHECK constraint on `pending`, `processing`, `sent`, `failed`), payload snapshot (whitelisted, hashed identifiers only), event_time, attempt_count, next_attempt_at, claimed_at, last_attempt_at, sent_at, last_error (Safe_Response), last_response (Safe_Response), and created_at.
3. THE migration SHALL create explicitly named indexes for Status with `next_attempt_at`, `event_name`, and `booking_id`.
4. THE Event_Emitter SHALL create Outbox_Events inside the same database transaction as the business change, so that a rollback of the business change leaves no Outbox_Event.
5. IF Outbox_Event creation raises an unexpected error, THEN THE Event_Emitter SHALL roll back only its own savepoint and SHALL NOT roll back the booking, status change, or payment.
6. THE Event_Emitter SHALL make no Meta network call during a booking, accept, or payment request.
7. WHILE the integration enabled flag is off, THE Event_Emitter SHALL create no Outbox_Event.
8. WHILE server tracking is off and the integration is enabled, THE Event_Emitter SHALL create no Outbox_Event.
9. WHEN the integration is disabled, THE Tracking_System SHALL preserve all existing Outbox_Event rows and attribution data.
10. WHEN the integration is re-enabled, THE Tracking_System SHALL NOT back-fill events for business changes that occurred while disabled.

### Requirement 12: Delivery job

**User Story:** As an operator, I want a cron-run job to deliver events with retries, so that delivery survives crashes and Meta outages on a small VPS.

#### Acceptance Criteria

1. THE Tracking_System SHALL provide the CLI module `python -m app.jobs.deliver_meta_events` and a cron or systemd timer entry in `deploy/cron/` that runs every minute.
2. WHEN the Delivery_Job runs, THE Delivery_Job SHALL claim up to a configured batch size of Outbox_Events with Status `pending` and `next_attempt_at` at or before now, using `SELECT ... FOR UPDATE SKIP LOCKED`, and set them to `processing` with `claimed_at` set.
3. WHEN the Delivery_Job sends an Outbox_Event and Meta returns a success response, THE Delivery_Job SHALL set Status to `sent`, set `sent_at`, store the Safe_Response, and increment `attempt_count`.
4. IF Meta returns a transient failure (network error, timeout, `429`, or `5xx`), THEN THE Delivery_Job SHALL set Status to `pending`, increment `attempt_count`, store the Safe_Response in `last_error`, and set `next_attempt_at` using exponential backoff.
5. IF Meta returns a permanent client error (`4xx` other than `429`), THEN THE Delivery_Job SHALL set Status to `failed` and store the Safe_Response in `last_error`.
6. IF `attempt_count` reaches the configured maximum (default 8), THEN THE Delivery_Job SHALL set Status to `failed` and mark the Outbox_Event as Exhausted.
7. WHEN the Delivery_Job starts, THE Delivery_Job SHALL return to `pending` every Outbox_Event with Status `processing` and `claimed_at` older than the configured stale timeout (default 10 minutes), without incrementing `attempt_count` and without altering Event_ID.
8. WHEN the Delivery_Job calls Meta, THE Meta_Client SHALL apply a request timeout of at most 10 seconds.
9. THE Delivery_Job SHALL commit each Outbox_Event result in its own transaction so that one failure does not affect other events.
10. WHEN the Delivery_Job runs with no eligible Outbox_Events, THE Delivery_Job SHALL exit with status 0 without calling Meta.
11. WHILE the integration is disabled or server tracking is off, THE Delivery_Job SHALL not send any Outbox_Event and SHALL leave pending rows unchanged.
12. IF the Access_Token or pixel/dataset ID is not configured, THEN THE Delivery_Job SHALL leave pending rows unchanged and log a single configuration warning per run.
13. THE Delivery_Job SHALL be idempotent: running it twice in succession SHALL NOT send an already `sent` Outbox_Event.
14. THE Delivery_Job SHALL emit JSON logs to stdout containing event name, Event_ID, status, attempt count, and HTTP status code, and containing no PII or token.
15. THE Delivery_Job SHALL cap per-run work to a configured batch size so that memory use stays within the API container's budget.

### Requirement 13: Meta payload construction and privacy

**User Story:** As an owner, I want only safe, normalised customer data sent to Meta, so that I respect privacy and Meta can match events.

#### Acceptance Criteria

1. THE Payload_Builder SHALL build each server event from an explicit whitelist of fields and SHALL ignore all other booking fields.
2. THE Payload_Builder SHALL send these `user_data` fields when available: hashed phone (`ph`), hashed email (`em`), `client_ip_address`, `client_user_agent`, `fbp`, `fbc`.
3. THE Payload_Builder SHALL normalise the phone number to digits only with country code (default `91` for 10-digit Indian numbers) before hashing with SHA-256 lowercase hex.
4. THE Payload_Builder SHALL normalise the email by trimming whitespace and lowercasing before hashing with SHA-256 lowercase hex.
5. THE Payload_Builder SHALL omit any `user_data` field that is empty or invalid after normalisation.
6. THE Payload_Builder SHALL send `client_ip_address`, `client_user_agent`, `fbp`, and `fbc` unhashed, as Meta requires.
7. THE Payload_Builder SHALL send `event_name`, `event_time` (Unix seconds), `event_id`, `action_source` equal to `website`, and `event_source_url` equal to the booking's landing or enquiry page URL without query-string PII.
8. THE Payload_Builder SHALL send in `custom_data` only: `value`, `currency`, `content_name`, `content_category`, and `content_type`, where applicable to the event.
9. THE Payload_Builder SHALL exclude customer name, internal notes, booking notes, staff notes, coupon internals, internal classifications, admin comments, special-request text, payment method, and payment reference.
10. WHEN a Test_Event_Code is configured, THE Meta_Client SHALL include `test_event_code` in the request.
11. WHILE no Test_Event_Code is configured, THE Meta_Client SHALL omit `test_event_code`.
12. THE Meta_Client SHALL send the Access_Token only in the HTTPS request to the Meta Graph API and SHALL send the request to the configured dataset ID and API version.
13. THE Payload_Builder SHALL be a pure function, so that identical inputs yield identical output.
14. IF the Meta payload contains a value that matches the stored Access_Token, THEN THE Tracking_System SHALL redact that value from any stored or logged text.

### Requirement 14: Admin configuration screen

**User Story:** As an admin, I want one screen to configure tracking and test it, so that I can set it up without developer help.

#### Acceptance Criteria

1. THE Admin_Panel SHALL provide the route Settings → Marketing & Integrations → Meta Ads Tracking with tabs or sections: Overview, Configuration, Event Monitoring.
2. THE Configuration section SHALL provide fields: enable integration, Pixel ID, Access_Token, Dataset ID, Graph API version, Test_Event_Code, browser-tracking on/off, server-tracking on/off.
3. THE Configuration section SHALL provide a Save action and a Test Connection action.
4. THE Admin_Panel SHALL validate the form with react-hook-form and zod, with rules that mirror the API.
5. WHEN the Access_Token is already set, THE Admin_Panel SHALL show a masked placeholder and SHALL show the token field as empty and optional.
6. WHEN an Admin_User saves the form, THE Admin_Panel SHALL send the Access_Token only if the user typed a new value.
7. WHEN an Admin_User selects Test Connection, THE API SHALL call Meta with the stored token and dataset ID and return `ok` or a Safe_Response error without sending any customer event.
8. IF Test Connection fails, THEN THE Admin_Panel SHALL display the Safe_Response error and keep the form values.
9. IF a pixel ID contains non-digit characters, THEN THE API SHALL reject the request with `422`.
10. IF a Graph API version does not match the pattern `v` followed by digits and a dot and digits, THEN THE API SHALL reject the request with `422`.
11. THE Admin_Panel SHALL display Configuration, Overview, and Event Monitoring so that every action is usable at a viewport width of 360 px.
12. THE Admin_Panel SHALL be `noindex` as for all admin pages.
13. THE API SHALL record every Meta_Settings change in an audit log entry that contains the admin user ID, changed field names, and a flag for token replacement, and contains no token value.

### Requirement 15: Overview dashboard

**User Story:** As an admin, I want a status summary, so that I can tell at a glance whether tracking works.

#### Acceptance Criteria

1. THE Admin_Panel SHALL display on the Overview: integration enabled status, browser pixel status, server (CAPI) status, last successful send time, last failure time, total sent, total failed, total pending, sent in the last 24 hours, and sent in the last 7 days.
2. THE API SHALL compute Overview counts from `meta_events` through a single admin endpoint without client-side aggregation of paged lists.
3. THE Admin_Panel SHALL show "Pixel configured" only when a pixel ID is saved and browser tracking is on.
4. THE Admin_Panel SHALL show "CAPI configured" only when an Access_Token, dataset ID, and server tracking flag are set.
5. IF any Outbox_Event is Exhausted, THEN THE Admin_Panel SHALL display a visible warning with the exhausted count and a link to the filtered event list.
6. WHEN the Overview is loaded on a 360 px wide screen, THE Admin_Panel SHALL stack the metric cards in a single column.

### Requirement 16: Event monitoring

**User Story:** As an admin, I want to search and inspect events, so that I can diagnose why a conversion is missing.

#### Acceptance Criteria

1. THE Admin_Panel SHALL list Outbox_Events showing: event name, Event_ID, related booking reference, source (`browser` or `server`), Status, created time, last attempt time, retry count, and Safe_Response or error.
2. THE API SHALL support filtering by event name, Status, created date range, and booking reference.
3. THE API SHALL support text search on Event_ID and booking reference.
4. THE API SHALL paginate the event list with a server-side page size and a stable sort by created time descending, then id descending.
5. WHEN an Admin_User opens an event, THE Admin_Panel SHALL show a detail view with the whitelisted payload with hashed identifiers, attempts, last error, last response, timestamps, and Exhausted marker.
6. THE detail view SHALL contain no Access_Token, no unhashed phone number, and no unhashed email address.
7. THE Admin_Panel SHALL render the event list as stacked cards at 360 px width and as a table at 768 px width or larger.
8. THE `meta_events` source column SHALL be `server` for every Outbox_Event, and the Admin_Panel SHALL display `browser` rows for Lead only as an informational derived marker `browser+server`.
9. IF a filter returns no rows, THEN THE Admin_Panel SHALL display an empty-state message.

### Requirement 17: Retry and diagnostics

**User Story:** As an admin, I want to retry failed events safely, so that a temporary outage does not permanently lose conversions.

#### Acceptance Criteria

1. WHEN an Admin_User retries a single Outbox_Event with Status `failed`, THE API SHALL set Status to `pending`, set `next_attempt_at` to now, and keep Event_ID, payload snapshot, and `attempt_count` history.
2. WHEN an Admin_User triggers bulk retry, THE API SHALL requeue all Eligible_Events matching the active filter, up to a configured limit per request.
3. IF an Admin_User retries an Outbox_Event with Status `sent`, THEN THE API SHALL return `409` and leave the event unchanged.
4. IF an Admin_User retries an Outbox_Event with Status `processing`, THEN THE API SHALL return `409` and leave the event unchanged.
5. WHEN an Admin_User retries an Exhausted Outbox_Event, THE API SHALL reset its retry counter for the new cycle, record the manual retry in the audit log, and keep Event_ID unchanged.
6. THE Admin_Panel SHALL display last error, attempt count, last successful response, and an Exhausted marker on the event detail view.
7. WHEN an admin retry succeeds, THE Tracking_System SHALL deliver the event with the same Event_ID so that Meta deduplicates.
8. THE API SHALL create no new Outbox_Event as a result of any retry action.
9. THE Admin_Panel SHALL require a confirmation step for bulk retry showing the number of affected events.

### Requirement 18: Disabled and partial configuration behaviour

**User Story:** As an admin, I want to turn tracking off cleanly, so that no data leaves the system while it is off.

#### Acceptance Criteria

1. WHILE the integration is disabled, THE Pixel_Loader SHALL load no Meta script.
2. WHILE the integration is disabled, THE Event_Emitter SHALL create no Outbox_Event, as described in assumption A5.
3. WHILE the integration is disabled, THE Delivery_Job SHALL make no call to Meta.
4. WHILE browser tracking is off and server tracking is on, THE Tracking_System SHALL deliver server events and load no browser pixel.
5. WHILE server tracking is off and browser tracking is on, THE Tracking_System SHALL fire browser events and create no Outbox_Event.
6. WHILE the integration is disabled, THE Admin_Panel SHALL still show existing Outbox_Events and Overview counts.
7. WHEN an Admin_User disables the integration while Outbox_Events are `pending`, THE Tracking_System SHALL keep those events `pending` and unchanged.
8. WHEN no Meta_Settings row exists, THE Tracking_System SHALL behave as disabled.

### Requirement 19: Reliability and performance isolation

**User Story:** As an owner, I want tracking problems never to affect customers' bookings, so that revenue is protected.

#### Acceptance Criteria

1. IF Meta is unreachable, THEN THE API SHALL complete booking creation, accept, and payment-recording requests with no change in outcome.
2. THE Event_Emitter SHALL add at most one indexed insert per business change to the request path.
3. THE Tracking_System SHALL add no always-running process and no service that idles above 50 MB.
4. THE Delivery_Job SHALL run as a short-lived process that exits after each run.
5. WHEN the VPS or API restarts during delivery, THE Delivery_Job SHALL recover `processing` rows using the stale timeout in requirement 12.7.
6. THE Tracking_System SHALL not change pricing, availability, booking status rules, or payment rules.

### Requirement 20: Privacy policy and logging

**User Story:** As an owner, I want the privacy policy to mention tracking and logs to stay free of personal data, so that I stay transparent and safe.

#### Acceptance Criteria

1. THE Customer_Site privacy policy page SHALL state that Meta Pixel, cookies, and server-side Meta event reporting are used for advertising measurement.
2. THE Tracking_System SHALL add no consent banner or consent flow.
3. THE API SHALL write no phone number, email address, customer name, IP address, User-Agent, or token to logs for Meta tracking.
4. THE API SHALL log Meta tracking events as JSON to stdout with booking reference, event name, Event_ID, and status only.
5. THE Tracking_System SHALL transmit customer identifiers to Meta only in SHA-256 hashed form, except `client_ip_address`, `client_user_agent`, `fbp`, and `fbc`.

### Requirement 21: Documentation

**User Story:** As an owner, I want step-by-step documentation, so that I can set up and troubleshoot Meta tracking myself.

#### Acceptance Criteria

1. THE Tracking_System SHALL include documentation under `docs/` for Meta Ads tracking.
2. THE documentation SHALL describe how to create a Meta Pixel and how to find the Pixel ID.
3. THE documentation SHALL describe how to generate a Conversions API access token in Meta Events Manager.
4. THE documentation SHALL describe how to configure the Admin_Panel screen, including the Test_Event_Code.
5. THE documentation SHALL describe how to verify each event (PageView, ViewContent, Lead, BookingConfirmed, Purchase) in Meta Test Events.
6. THE documentation SHALL explain deduplication and event IDs.
7. THE documentation SHALL include troubleshooting for failed and exhausted events and for missing events.
8. THE documentation SHALL describe token rotation and enabling and disabling the integration.
9. THE documentation SHALL list the manual steps required in Meta Business Manager (for example marking BookingConfirmed and Purchase as optimisation events, and verifying the domain).
10. THE documentation SHALL describe the installation of the delivery job timer and the `APP_ENCRYPTION_KEY` backup and rotation procedure.
11. THE `.env.example` file SHALL list every new environment variable: `APP_ENCRYPTION_KEY`, delivery batch size, maximum attempts, backoff base and cap, stale timeout, and Meta request timeout.

### Requirement 22: Required test cases

**User Story:** As a developer, I want explicit test coverage for money, access control, and token security, so that regressions are caught before release.

#### Acceptance Criteria

1. THE API test suite SHALL run on real PostgreSQL and cover each case listed in the acceptance criteria below.
2. THE test suite SHALL include a Pixel on/off test: public config returns `enabled=false` and no pixel ID when disabled, and returns the pixel ID when enabled.
3. THE test suite SHALL include a test that a successful enquiry creates exactly one Lead Outbox_Event with Event_ID `lead-{booking_id}` and returns the same `event_id` to the browser.
4. THE test suite SHALL include a test that an enquiry failing with `409` or `422` creates no Outbox_Event.
5. THE test suite SHALL include a test that a Staff_Booking creates no Outbox_Event for creation, accept, or payment.
6. THE test suite SHALL include a test that first accept creates exactly one BookingConfirmed with value equal to the booking total divided by 100.
7. THE test suite SHALL include a test that accept → reject → accept again creates exactly one BookingConfirmed.
8. THE test suite SHALL include a test that an accept rejected for insufficient advance creates no Outbox_Event.
9. THE test suite SHALL include a test that recording a payment of `N` paise creates one Purchase with value `N / 100`, not the booking total.
10. THE test suite SHALL include a test that two payments create two Purchase events with distinct Event_IDs and their own amounts.
11. THE test suite SHALL include a test that a negative reversal row and a zero-amount row create no Purchase.
12. THE test suite SHALL include a test that concurrent emits of the same `(event_name, event_id)` yield exactly one row.
13. THE test suite SHALL include a test that two concurrent Delivery_Job runs send each event exactly once.
14. THE test suite SHALL include queue-processing tests: success marks `sent`; timeout, `429`, and `5xx` reschedule with growing backoff; a `4xx` marks `failed`; reaching maximum attempts marks Exhausted.
15. THE test suite SHALL include a restart-recovery test that a stale `processing` row returns to `pending` and is delivered with the same Event_ID, and that a fresh `processing` row is left untouched.
16. THE test suite SHALL include a test that an Outbox_Event insert failure does not roll back the booking, accept, or payment.
17. THE test suite SHALL include a test that a Meta outage does not change the response of booking creation, accept, or payment recording.
18. THE test suite SHALL include retry tests: failed → pending with the same Event_ID, `sent` and `processing` return `409`, bulk retry only touches Eligible_Events, and retry creates no new row.
19. THE test suite SHALL include permission tests: each admin Meta endpoint returns `401` for anonymous, `403` for staff, and `200` for admin.
20. THE test suite SHALL include token-security tests: the token is stored encrypted (stored value differs from plaintext and decrypts back), never appears in any API response, log output, Outbox_Event row, error text, or audit log entry, and a changed token replaces the old one while an omitted token keeps it.
21. THE test suite SHALL include a test that the Payload_Builder hashes phone and email per normalisation rules, omits invalid values, and contains no field outside the whitelist (including internal notes and customer name).
22. THE test suite SHALL include a test that `test_event_code` is present in the request only when configured.
23. THE test suite SHALL include attribution persistence tests: first-touch and last-touch are stored against the booking, malformed attribution is discarded without failing the booking, and IP address and User-Agent are stored.
24. THE test suite SHALL include a disabled-behaviour test: no Outbox_Event is created, the Delivery_Job makes no Meta call, existing rows are preserved, and re-enabling creates no back-filled events.
25. THE Customer_Site Vitest suite SHALL cover: PageView fires once per load, ViewContent fires on plan pages with name and category, no events fire when disabled, Lead fires only after a successful enquiry with the returned `event_id`, no second Lead on re-render, and config-fetch failure leaves the page working.
26. THE Customer_Site Vitest suite SHALL cover: first-touch is never overwritten, last-touch is replaced by newer campaign visits, `_fbc` is derived from `fbclid` in Meta format when the cookie is absent, and storage-unavailable does not throw.
27. THE Admin_Panel Vitest suite SHALL cover: token field masked and omitted from the save payload when untouched, Meta navigation hidden for non-admins, filters and pagination, retry confirmation, and the Exhausted warning.
28. THE change SHALL NOT be considered complete until `ruff`, `pytest`, `eslint`, and `vitest` pass.
