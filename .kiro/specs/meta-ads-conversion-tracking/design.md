# Design Document

## Overview

This feature adds Meta Pixel (browser) and Meta Conversions API (server) tracking to Cinematic Celebration. It is built on four ideas that keep it small, safe, and cheap to run on the 1 GB VPS:

1. **Transactional outbox.** Business code (public enquiry, accept, record payment) inserts one row into `meta_events` inside its own transaction. It never calls Meta. A short-lived cron CLI job (`python -m app.jobs.deliver_meta_events`) delivers rows with retries.
2. **Server-authoritative payloads.** The payload is built from database rows by a pure whitelist function and snapshotted when the outbox row is created. The client sends only attribution hints, never values or totals.
3. **Website bookings are identified by data, not a flag.** A booking is a Website_Booking if and only if it has a row in `booking_attributions`. Only `create_customer_booking` inserts that row. Staff bookings and legacy bookings have none, so they never produce events.
4. **Fail-open everywhere.** Any tracking failure (emitter, cipher, Meta, browser script) must never change the outcome of a booking, accept, or payment request, or break the customer site.

### Decisions at a glance

| Topic | Decision |
|---|---|
| Token encryption | Fernet from the `cryptography` package. Not present transitively today, so it is added (justified below). |
| Meta HTTP client | Stdlib `urllib.request`. `httpx` is a dev-only dependency, so it is not available in production. Timeout 10 s. |
| Endpoint | `POST https://graph.facebook.com/{version}/{dataset_id}/events` |
| Test Connection | `GET https://graph.facebook.com/{version}/{dataset_id}?fields=id,name`. No event is sent. |
| Attribution storage | New one-to-one table `booking_attributions` (also the Website_Booking marker). |
| Website vs staff marker | Existence of a `booking_attributions` row. No change to the `bookings` table. |
| Scheduler | Host cron line in `deploy/cron/crontab`, same pattern as `expire_pending`. |
| Migration | Alembic revision `0024` (after `0023_add_admin_only_decor_category`). |
| `meta_events.source` | Always `server`. The API derives a display `channel` (`browser+server` for Lead, `server` otherwise). |

### Dependency additions

| Package | Pin | Justification | Memory / cost |
|---|---|---|---|
| `cryptography` | `==43.0.3` (verify the latest 43.x/44.x patch at implementation time) | Fernet (AES-128-CBC + HMAC-SHA256, authenticated) for the stored Access_Token. Rolling our own cipher is not acceptable. A search of `pyproject.toml` found no existing dependency that provides it (`argon2-cffi` uses `cffi`, PyJWT's crypto extra is not installed, `boto3` does not require it). | Binary wheel, about 4 MB on disk. It is imported lazily only when the token is encrypted or decrypted, so idle RSS is unchanged. Cost: $0. |

No other dependency is added. Meta HTTP uses `urllib`. Hashing uses `hashlib`. The frontends add no npm packages.

### Mandatory verification during implementation

- **Graph API version.** The default is configuration, not code: `META_DEFAULT_GRAPH_API_VERSION` in env (placeholder `v21.0`) seeds `meta_settings.graph_api_version` on first save. Meta's documentation search results were inconsistent about the current latest version, so the implementer MUST check Meta's official versioning and Conversions API pages, set the env default to a currently supported version, and record the date in `docs/META_TRACKING.md`.
- **Payload field names, event_time window (events older than 7 days are rejected by Meta), and `test_event_code` placement** MUST be re-checked against the official Conversions API "Using the API" and "Customer Information Parameters" pages.

## Architecture

```mermaid
flowchart LR
  subgraph Browser["Customer site (static, Cloudflare Pages)"]
    TS[Touch_Store<br/>localStorage + _fbp/_fbc]
    PL[Pixel_Loader<br/>lazy fbq]
  end
  subgraph API["FastAPI (existing process)"]
    PR[public router<br/>bookings, meta-tracking/config]
    AR[admin router<br/>/admin/meta-tracking/*]
    SV[services<br/>booking, payments]
    EM[meta_tracking.emit_*]
    PB[meta_payload<br/>pure builder]
  end
  subgraph DB["PostgreSQL"]
    BK[(bookings, payments)]
    BA[(booking_attributions)]
    ME[(meta_events outbox)]
    MS[(meta_settings)]
  end
  subgraph Job["cron every minute (short-lived)"]
    DJ[deliver_meta_events]
    MC[integrations/meta_capi.py]
  end
  Meta[(Meta Graph API)]

  TS --> PL
  PL -- "fbq events + eventID" --> Meta
  Browser -- "POST /public/bookings + attribution" --> PR
  PR --> SV --> BK
  SV --> BA
  SV --> EM --> PB
  EM -- "savepoint + ON CONFLICT DO NOTHING" --> ME
  EM -. reads .-> MS
  DJ -- "FOR UPDATE SKIP LOCKED" --> ME
  DJ --> MC -- "HTTPS, 10 s timeout" --> Meta
  AR --> MS
  AR --> ME
```

### Layering (follows `structure.md`)

`routers -> services -> models`. `integrations` is called only by services (and by the job, which calls the service layer).

| Layer | New files |
|---|---|
| core | `core/crypto.py` (Token_Cipher), additions to `core/config.py` |
| models | `models/meta_settings.py`, `models/meta_event.py`, `models/meta_audit_log.py`, `models/booking_attribution.py` |
| schemas | `schemas/meta_tracking.py` (settings, overview, event, filters, `AttributionIn`, `TouchIn`, `ClientContext`), additions to `schemas/booking.py` |
| services | `services/meta_payload.py` (pure), `services/meta_tracking.py` (settings, emitter, admin operations, overview), `services/meta_delivery.py` (claim, classify, backoff, result application) |
| integrations | `integrations/meta_capi.py` (urllib client + `get_meta_client()` factory so tests inject a fake) |
| routers | `routers/admin/meta_tracking.py`, `routers/public/meta_tracking.py` |
| jobs | `jobs/deliver_meta_events.py` |

`app/main.py` registers the two routers. `_rebuild_schemas()` gets `"app.schemas.meta_tracking"` appended to its module list.

## Components and Interfaces

### 1. Token_Cipher (`core/crypto.py`)

```python
class TokenCipherError(Exception):
    """Raised with a stable `code` ('key_missing' | 'key_invalid' | 'decrypt_failed')."""
    def __init__(self, code: str) -> None: ...

def encrypt_token(plaintext: str) -> str: ...   # returns Fernet token (str)
def decrypt_token(ciphertext: str) -> str: ...  # raises TokenCipherError
def generate_key() -> str: ...                  # used by docs/tests only
```

- `APP_ENCRYPTION_KEY` is a **Fernet key**: 32 random bytes, URL-safe base64 encoded (44 characters). It is used directly (no KDF), which satisfies requirement 1.2 because the key is the environment-supplied secret.
- Generation command (documented in `.env.example` and `docs/META_TRACKING.md`):

  ```
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```
- `cryptography` is imported inside the functions (lazy). Missing key gives `TokenCipherError("key_missing")`; a malformed key gives `key_invalid`; a bad ciphertext or wrong key gives `decrypt_failed`. Exception messages never contain key or token material.
- Rotation: change `APP_ENCRYPTION_KEY`, then re-enter the Meta token in the admin screen. Until then the job exits non-zero with `token_decrypt_failed` and leaves rows untouched (requirement 1.5). The key MUST be backed up with the other secrets, because losing it makes the stored token unrecoverable (re-enter the token to recover).

### 2. Meta client (`integrations/meta_capi.py`)

```python
@dataclass(frozen=True)
class MetaResult:
    ok: bool
    http_status: int | None          # None for network error / timeout
    transient: bool                  # meaningful when ok is False
    body: str                        # raw text, truncated to 8 KB BEFORE redaction by caller
    error_code: str | None           # 'timeout' | 'network_error' | 'http_4xx' | 'http_429' | 'http_5xx'

class MetaClient(Protocol):
    def send_event(self, *, api_version: str, dataset_id: str, access_token: str,
                   event: dict, test_event_code: str | None) -> MetaResult: ...
    def check_connection(self, *, api_version: str, dataset_id: str,
                         access_token: str) -> MetaResult: ...

def get_meta_client() -> MetaClient: ...   # UrllibMetaClient; tests monkeypatch this
```

Details:

- `UrllibMetaClient` uses `urllib.request.Request` with `timeout=settings.META_REQUEST_TIMEOUT_SECONDS` (default 10, hard-capped at 10 in code via `min(value, 10)`).
- `send_event` POSTs JSON to `https://graph.facebook.com/{api_version}/{dataset_id}/events` with body `{"data": [event], "access_token": "<token>", "test_event_code": "<code>"}`. `test_event_code` is added only when non-empty (requirements 13.10, 13.11). The token travels only in the HTTPS request body. One event per request keeps per-event commit simple.
- `api_version` and `dataset_id` are re-validated against `^v\d+\.\d+$` and `^\d+$` before building the URL, so a corrupted settings row cannot redirect the request. The host is a module constant, never configurable.
- **Test Connection** uses `GET https://graph.facebook.com/{api_version}/{dataset_id}?fields=id,name&access_token=<token>`. It proves the token is valid and can read the dataset without sending any customer event (requirement 14.7). The URL is never logged. The service layer passes the response through `to_safe_response`. If Meta's official docs show a better read-only probe at implementation time, only this method changes.
- Classification (single pure function `classify(http_status, exc)` so it is property-testable):
  - success: HTTP 2xx
  - transient: `socket.timeout`/`TimeoutError`, `URLError`, `ConnectionError`, HTTP 408, 429, and 5xx
  - permanent: all other 4xx (includes invalid token and malformed event, which an admin fixes and then retries manually)
- Redirects are not followed (a custom opener with no redirect handler), so the token cannot be forwarded to another host.

### 3. Payload_Builder (`services/meta_payload.py`, pure)

```python
@dataclass(frozen=True)
class PayloadInput:
    event_name: str                 # 'Lead' | 'BookingConfirmed' | 'Purchase'
    event_id: str
    event_time: datetime            # tz-aware
    phone: str | None
    email: str | None
    client_ip: str | None
    user_agent: str | None
    fbp: str | None
    fbc: str | None
    event_source_url: str | None
    value_paise: int | None         # None for Lead
    plan_name: str | None
    plan_category: str | None

def normalize_phone(raw: str | None) -> str | None
def normalize_email(raw: str | None) -> str | None
def sha256_hex(value: str) -> str
def strip_query(url: str | None) -> str | None
def build_event(inp: PayloadInput) -> dict       # whitelist only; deterministic
```

Rules (requirements 13.1 to 13.9, 13.13):

- Phone: keep digits only; strip leading zeros; a 10-digit number gets `91` prefixed; a 12-digit number starting `91` is kept; anything else (fewer than 10 digits or more than 15) returns `None` and the field is omitted. Hash is lowercase hex SHA-256.
- Email: `strip().lower()`, must contain exactly one `@` with non-empty local and domain parts, otherwise `None`.
- `user_data` fields are sent as hash lists per Meta convention (`"ph": [hash]`, `"em": [hash]`); `client_ip_address`, `client_user_agent`, `fbp`, `fbc` are plain. Empty or invalid values are omitted, never sent as empty strings.
- Top level: `event_name`, `event_time` (integer Unix seconds), `event_id`, `action_source: "website"`, `event_source_url` (query string and fragment removed; omitted if absent), `user_data`, `custom_data`.
- `custom_data` is built only from: `value` (rupees as a decimal number: `value_paise / 100`), `currency: "INR"`, `content_name`, `content_category`, `content_type: "product"`. Lead has no `value` or `currency` (requirement 6.9). BookingConfirmed and Purchase have both.
- Inputs not listed in `PayloadInput` (customer name, notes, message, coupon, special-request text, payment method and reference) are never read, which makes the whitelist structural rather than a filter.
- The function has no I/O and no clock access.

### 4. Safe_Response (`services/meta_payload.py`)

```python
def to_safe_response(raw: str | None, secrets: Sequence[str] = ()) -> str
```

Applied in this order: replace every non-empty `secrets` item (the plaintext token) with `[redacted]`; regex-replace `access_token=<value>` and `"access_token":"<value>"` patterns; replace token-shaped strings (`EA[A-Za-z0-9]{20,}`), e-mail addresses, and digit runs of 10 or more with `[redacted]`; collapse control characters; truncate to 2,000 characters. It is used for `last_error`, `last_response`, Test Connection output, and any log field that carries Meta text (requirements 1.10, 13.14).

### 5. Event_Emitter (`services/meta_tracking.py`)

```python
EVENT_LEAD = "Lead"; EVENT_CONFIRMED = "BookingConfirmed"; EVENT_PURCHASE = "Purchase"

def lead_event_id(booking_id: int) -> str       # f"lead-{booking_id}"
def confirmed_event_id(booking_id: int) -> str  # f"confirmed-{booking_id}"
def purchase_event_id(payment_id: int) -> str   # f"purchase-{payment_id}"

def emit_lead(db: Session, booking: Booking) -> None
def emit_booking_confirmed(db: Session, booking: Booking) -> None
def emit_purchase(db: Session, booking: Booking, payment: Payment) -> None
```

Shared internal path `_emit(db, booking, event_name, event_id, value_paise, event_time)`:

1. Load `meta_settings` (one primary-key select). If no row, `enabled` is false, or `server_tracking_enabled` is false, return (requirements 11.7, 11.8, 18.2, 18.5, 18.8). This is the only read added to the request path besides the attribution lookup below.
2. Load the booking's `booking_attributions` row by primary key. If absent, return (Staff_Booking or legacy booking: requirements 8.4, 9.5).
3. For Purchase, return if `payment.amount_paise <= 0` (requirements 9.4, 9.6).
4. Inside `with db.begin_nested():` (a SAVEPOINT) build the payload with `build_event`, then execute `insert(MetaEvent).values(...).on_conflict_do_nothing(constraint="uq_meta_events_event_name_event_id")`. This is the "at most one indexed insert" of requirement 19.2.
5. Wrap steps 1 to 4 in `try/except Exception`. On error the savepoint has already rolled back; log `meta_emit_failed` with `event_name`, `booking_reference`, and an `error_code` (the exception class name, never `str(exc)`), and return normally (requirements 6.7, 11.5).

Hook placement (all inside the existing business transaction, before the existing `db.commit()`):

| Hook | Location | Notes |
|---|---|---|
| Lead | `create_customer_booking`, after `_add_booking_items`, coupon redemption, and `write_booking_event("created")`, before `db.commit()` | `booking.id` exists after `db.flush()`. The attribution row is inserted just before `emit_lead`. A `409` or `422` path raises before this point, so no event is created (requirement 6.4). |
| BookingConfirmed | `accept_booking`, after `booking.status = "accepted"` and `write_booking_event`, before `db.commit()` | Runs only after the advance check passes, so an `AcceptRequiresAdvanceError` creates nothing (8.6). The admin override path is the same code path (8.7). A re-accept after reject, expire, review, or cancel hits the unique constraint and is a no-op (8.3). |
| Purchase | `record_payment`, after `db.flush()` assigns `payment.id` and after the `payment_recorded` booking event, before `db.commit()` | Positive amount only. `void_payment` writes a negative reversal row and has no hook (9.4). A future gateway that creates payment rows through `record_payment` (or calls `emit_purchase` itself) reuses the same emitter (9.11). |

`update_booking` currently contains no status transition (its only status code is the editable-status gate), so requirement 8.8 holds today without a hook. If a future change lets an edit set `status = "accepted"`, it MUST call `emit_booking_confirmed`, which is idempotent by construction.

`create_admin_booking` (which creates `accepted` bookings) gets **no** hook and no attribution row, so staff bookings are excluded for creation, accept, and payment (requirement 22.5).

Event timing and values:

| Event | `event_time` | `value` |
|---|---|---|
| Lead | `booking.created_at` | none |
| BookingConfirmed | `now()` at accept | `booking.total_paise / 100`, read from the booking row after server-side pricing (8.2, 8.9) |
| Purchase | `payment.received_at` | `payment.amount_paise / 100` (9.2, 9.3) |

The payload is stored in `meta_events.payload` at creation, so a later booking edit never changes a pending event (8.10).

### 6. Delivery job (`jobs/deliver_meta_events.py` + `services/meta_delivery.py`)

```python
def main() -> int          # exit code: 0 ok / nothing to do, 1 token decrypt failure
```

Run flow:

1. Open one `SessionLocal()`. Load `meta_settings`.
2. **Recover stale rows first** (always, even when disabled, so rows do not stay stuck):

   ```sql
   UPDATE meta_events SET status='pending', claimed_at=NULL
   WHERE status='processing' AND claimed_at < now() - make_interval(secs => :stale);
   ```
   `attempt_count` and `event_id` are untouched (12.7).
3. Gate: if there is no settings row, or `enabled` is false, or `server_tracking_enabled` is false, log `meta_delivery_skipped` with `reason`, exit 0 without calling Meta (12.11, 18.3). If the token, pixel/dataset ID, or API version is missing, log one `meta_delivery_not_configured` warning and exit 0 (12.12).
4. Decrypt the token. On `TokenCipherError`, log `token_decrypt_failed` (error code only) and return 1 without touching rows (1.5).
5. **Claim** in one short transaction:

   ```sql
   WITH picked AS (
     SELECT id FROM meta_events
     WHERE status='pending' AND next_attempt_at <= now()
     ORDER BY next_attempt_at, id
     LIMIT :batch FOR UPDATE SKIP LOCKED)
   UPDATE meta_events e SET status='processing', claimed_at=now()
   FROM picked WHERE e.id = picked.id RETURNING e.id, e.claimed_at;
   ```
   In SQLAlchemy 2.0 this is `select(...).with_for_update(skip_locked=True).limit(batch)` followed by an `update(...)`. Commit immediately. If nothing is claimed, exit 0 without calling Meta (12.10).
6. For each claimed row, sequentially: read payload, call `client.send_event` (no DB transaction open during the network call), then apply the result in **its own transaction** (12.9):

   ```sql
   UPDATE meta_events SET ... WHERE id=:id AND status='processing' AND claimed_at=:claimed_at;
   ```
   The `claimed_at` guard means a worker that was recovered as stale and finishes late cannot overwrite a newer claim. Zero rows updated is logged and ignored.
7. Log one JSON line per event (`event_name`, `event_id`, `status`, `attempt_count`, `http_status`, `booking_reference`) and one summary line. No PII, token, IP, or User-Agent (12.14, 20.3, 20.4).
8. Close the session and exit.

Result application (`attempt_count` here is the value after increment):

| Outcome | New status | Fields |
|---|---|---|
| 2xx | `sent` | `sent_at=now`, `last_attempt_at=now`, `attempt_count+=1`, `last_response=Safe_Response`, `last_error=NULL`, `last_http_status` |
| Transient and `attempt_count < META_MAX_ATTEMPTS` | `pending` | `attempt_count+=1`, `next_attempt_at = now + backoff(attempt_count)`, `claimed_at=NULL`, `last_error=Safe_Response` |
| Transient and `attempt_count >= META_MAX_ATTEMPTS` | `failed` (Exhausted) | same error fields, `claimed_at=NULL` |
| Permanent (4xx except 408/429) | `failed` | `attempt_count+=1`, `last_error=Safe_Response`, `claimed_at=NULL` |

Backoff (pure, property-tested):

```python
def backoff_seconds(attempt_count: int, base: int, cap: int) -> int:
    # attempt_count >= 1 after increment
    return min(cap, base * 2 ** (attempt_count - 1))
```

With defaults (base 60 s, cap 21,600 s) the delays are 60, 120, 240, 480, 960, 1,920, 3,840 seconds before the 8th attempt exhausts the event. The exponent is clamped (`min(attempt_count - 1, 30)`) so very large counters cannot create huge integers.

Exhausted is derived, not stored: `status = 'failed' AND attempt_count >= :max_attempts`.

Sizing invariant: `META_STALE_SECONDS` (default 600) must exceed `META_BATCH_SIZE * META_REQUEST_TIMEOUT_SECONDS` (default 20 x 10 = 200 s worst case). Settings validation logs a warning at job start if this is violated. Memory is bounded because at most one batch of rows (small JSON each) is in memory.

The job is idempotent: only `pending` rows are claimed, so `sent` rows are never reclaimed (12.13). Two simultaneous runs cannot claim the same row because of `SKIP LOCKED` plus the committed `processing` state (10.6, 22.13).

Cron entry appended to `deploy/cron/crontab`:

```
# Deliver queued Meta conversion events every minute (idempotent, short-lived).
* * * * * cd /opt/cinematic/New_Application/deploy && docker compose exec -T api python -m app.jobs.deliver_meta_events >> /var/log/cc/meta.log 2>&1
```

A systemd timer alternative (service + timer unit with `OnCalendar=*-*-* *:*:00`) is documented in `docs/META_TRACKING.md` for operators who prefer it.

### 7. Admin API

All routes live in `routers/admin/meta_tracking.py` with `APIRouter(prefix="/api/v1/admin/meta-tracking", dependencies=[Depends(require_role("admin"))])`, mirroring the other admin routers, so a new endpoint is protected by default (requirements 2.1 to 2.3). Routers stay thin and call one service function each.

| Method and path | Purpose | Request | Response |
|---|---|---|---|
| `GET /settings` | Read settings | none | `MetaSettingsRead` (`access_token_set`, `access_token_hint`, no token) |
| `PUT /settings` | Save settings | `MetaSettingsUpdate` (token optional) | `MetaSettingsRead` |
| `POST /test-connection` | Probe Meta | none | `{ ok: bool, message: str }` (Safe_Response) |
| `GET /overview` | Counters | none | `MetaOverview` |
| `GET /events` | List with filters and pagination | query params | `MetaEventPage` |
| `GET /events/retry-eligible-count` | Count for bulk-retry confirmation | same filters as list | `{ count: int, limit: int }` |
| `POST /events/retry-eligible` | Bulk requeue | `MetaEventFilters` body | `{ requeued: int }` |
| `GET /events/{event_id}` | Detail | none | `MetaEventDetail` |
| `POST /events/{event_id}/retry` | Retry one | none | `MetaEventRead` |

Static routes are declared before `/events/{event_id}`, and `event_id` is typed `int`.

Settings rules (`MetaSettingsUpdate`, Pydantic v2):

- `pixel_id`, `dataset_id`: `^\d{1,32}$` or empty/null (`422` otherwise, requirement 14.9).
- `graph_api_version`: `^v\d+\.\d+$` (14.10).
- `test_event_code`: `^[A-Za-z0-9_-]{0,64}$`.
- `access_token`: optional, `max_length=512`, whitespace-trimmed. `None` or empty string keeps the stored token (1.9); a non-empty value replaces it (1.8).
- `enabled=true` requires a pixel ID when `browser_tracking_enabled`, and an access token (existing or new) plus dataset ID when `server_tracking_enabled`; otherwise `422` with a clear message.
- If a non-empty token is submitted and `APP_ENCRYPTION_KEY` is missing or invalid, the service raises a `ValidationFailedError` (`422`) before writing anything, so the stored token is unchanged (1.4). The whole update runs in one transaction.

Responses never include the token. `MetaSettingsRead` has `access_token_set: bool` and `access_token_hint: str | None` (last 4 characters, stored in `access_token_last4` at save time so no decryption is needed to render the page, 1.7). The Pydantic models have no token field on read, and OpenAPI examples contain none (1.6).

`PUT /settings` writes a `meta_audit_log` row with `admin_user_id`, `action='settings_updated'`, and `details={"changed_fields": [...], "token_replaced": bool}` (14.13). Values are never logged, so the audit row cannot leak the token.

`GET /events` filters: `event_name`, `status`, `exhausted` (bool), `created_from`, `created_to` (dates interpreted in `Asia/Kolkata`), `booking_reference` (exact), `q` (substring on `event_id` or `booking_reference`, `ILIKE` with escaped wildcards), `page` (default 1), `page_size` (default 25, max 100). Sort is fixed: `created_at DESC, id DESC` (16.4). Each row includes the derived `channel`, `exhausted`, and `booking_reference`.

`GET /events/{id}` returns the stored payload with `client_ip_address` and `client_user_agent` replaced by the literal `"[stored]"` (and `fbp`/`fbc` shown as stored). Hashed `ph`/`em` appear only as hashes (16.5, 16.6).

Retry semantics (`services/meta_tracking.py`), each inside one transaction using `SELECT ... FOR UPDATE` on the row:

- `status='sent'` or `'processing'`: `409` (`meta_event_not_retryable`), row unchanged (17.3, 17.4).
- `status='failed'`: set `pending`, `next_attempt_at=now`. If Exhausted, also set `attempt_count=0` and record `retried_exhausted=true` in the audit row (17.5). Non-exhausted failures keep `attempt_count`.
- `status='pending'`: set `next_attempt_at=now` (harmless; makes "retry now" work).
- `event_id`, `payload`, and the row identity never change; no row is inserted (17.1, 17.8, 10.5).
- Bulk retry: select Eligible_Events (`status IN ('failed','pending')`) matching the filter, `LIMIT META_BULK_RETRY_LIMIT` (default 200), `FOR UPDATE SKIP LOCKED`, apply the same update, write one audit row with the count. The count endpoint returns `min(matching, limit)` so the confirm dialog shows the exact number that will be requeued (17.9). Retry works even while the integration is disabled; the rows then wait until it is re-enabled.

`GET /overview` runs one aggregate query with `COUNT(*) FILTER (...)`:

```
total_sent, total_failed, total_pending, exhausted_count,
sent_last_24h, sent_last_7d, last_sent_at (max sent_at), last_failed_at (max last_attempt_at where status='failed')
```

plus the configuration booleans: `enabled`, `pixel_configured` (pixel ID saved and browser on), `capi_configured` (token, dataset ID, and server flag set) (15.1 to 15.4). Counts do not depend on the enabled flag (18.6).

### 8. Public API

`GET /api/v1/public/meta-tracking/config` in `routers/public/meta_tracking.py`:

```python
class MetaPublicConfig(BaseModel):
    enabled: bool
    pixel_id: str | None

@router.get("/config", response_model=MetaPublicConfig)
@limiter.limit("60/minute")
def get_config(request: Request, response: Response, db: Session = Depends(get_db)) -> MetaPublicConfig:
    response.headers["Cache-Control"] = "public, max-age=60"
```

`enabled` is true only when the integration is enabled, browser tracking is on, and a pixel ID is saved; otherwise `{ "enabled": false, "pixel_id": null }` (3.2 to 3.5). No other field is returned. A missing settings row behaves as disabled (18.8). The route is added to the explicit public allowlist, and `max-age=60` is within the "at most 60 seconds" rule (3.6). Because the response is cacheable for up to 60 s, a settings change takes effect on the site within about one minute.

`POST /api/v1/public/bookings` changes:

- The router passes `ClientContext(ip=request.client.host, user_agent=request.headers.get("user-agent"))` to the service. `request.client.host` is the real client IP because uvicorn runs with `--proxy-headers` and a restricted `--forwarded-allow-ips` behind Caddy (as documented in `core/ratelimit.py`). The code never reads `X-Forwarded-For` itself, so a spoofed header from an untrusted source cannot override the IP (7.7). The implementer must confirm the Compose uvicorn flags still restrict forwarded IPs to the Caddy network.
- `CustomerBookingResult` gains `event_id: str` (`lead-{booking_id}`). It is returned whether or not tracking is enabled, because the browser Lead also needs it (6.1, 6.8). No totals are added.

### 9. Attribution input schemas (`schemas/booking.py`, `schemas/meta_tracking.py`)

```python
class TouchIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fbclid: str | None = Field(default=None, max_length=512)
    utm_source: str | None = Field(default=None, max_length=200)
    utm_medium: str | None = Field(default=None, max_length=200)
    utm_campaign: str | None = Field(default=None, max_length=200)
    utm_content: str | None = Field(default=None, max_length=200)
    utm_term: str | None = Field(default=None, max_length=200)
    landing_url: str | None = Field(default=None, max_length=500)   # query stripped server-side
    referrer: str | None = Field(default=None, max_length=500)
    captured_at: str | None = Field(default=None, max_length=40)
    fbc_created_ms: int | None = Field(default=None, ge=0)

class AttributionIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fbp: str | None = Field(default=None, max_length=200, pattern=r"^fb\.\d\.\d+\.\d+$")
    fbc: str | None = Field(default=None, max_length=700, pattern=r"^fb\.\d\.\d+\..+$")
    event_source_url: str | None = Field(default=None, max_length=500)
    first_touch: TouchIn | None = None
    last_touch: TouchIn | None = None
```

`BookingCreate` gains `attribution: Annotated[AttributionIn | None, BeforeValidator(_lenient_attribution)] = None`. `_lenient_attribution` calls `AttributionIn.model_validate(value)` in a `try/except ValidationError` and returns `None` on any failure. This means a malformed or oversized attribution payload is discarded and the booking is still created, while the rest of `BookingCreate` keeps its normal strict `422` behaviour (7.1, 7.4). Phone, email, and name are not accepted in attribution (`extra="ignore"` drops unknown keys).

### 10. Customer site

New module folder `apps/web/src/lib/tracking/`:

| File | Responsibility |
|---|---|
| `touch-store.ts` | Capture and read first/last touch; derive `_fbc`; read `_fbp`; safe storage wrappers |
| `pixel.ts` | Config fetch (3 s timeout), lazy `fbq` loader, `trackPageView`, `trackViewContent`, `trackLead` |
| `index.ts` | Re-exports, `initTracking()` (called once per page load), `getAttributionPayload()` |

**Wiring.** `layouts/Base.astro` gets one hoisted module script (`<script>import { initTracking } from '../lib/tracking'; initTracking();</script>`). Astro bundles it as a small separate chunk. It runs on every page, so attribution capture (requirement 5.7) and PageView both happen once per load. It does not depend on React islands.

**Touch store behaviour** (`touch-store.ts`):

- `captureTouch(now: number, search: string, href: string, referrer: string, cookies: string)` is pure over its inputs plus a `StorageLike` for easy testing.
- Storage keys: `cc_touch_first`, `cc_touch_last` (JSON in `localStorage`). All reads and writes are wrapped in `try/catch`; if storage is unavailable the functions return `null` and never throw (5.8).
- On each load: parse `fbclid` and `utm_*` from the query string. `hasCampaign = fbclid || any utm_*`.
  - If no first-touch exists, save one (even without campaign params) (5.2). Never overwrite it afterwards (5.3).
  - If `hasCampaign`, save or replace last-touch (5.4). Without campaign params, last-touch is left as is.
- `landing_url` is `origin + pathname` only (the query string is dropped, so no PII can ride in it) (5.1). The referrer is stored with its query string removed.
- `_fbc`: if the `_fbc` cookie exists, use it. Otherwise if `fbclid` is present, build `fb.1.<ms>.<fbclid>`, where `<ms>` is the original first-seen time for that same `fbclid` (reused from an existing touch record with the same `fbclid`, else `now`), stored as `fbc_created_ms` (5.5).
- `_fbp` is read from the cookie and recorded in the touch records written during that load (5.6). The pixel creates `_fbp` itself when loaded, so on the very first load it may be absent; `getAttributionPayload()` re-reads the cookie at submit time to pick it up.
- No name, phone, or email is ever stored (5.9).

**Pixel loader** (`pixel.ts`):

- `loadConfig()` caches one promise per page load: `fetch(<PUBLIC_API_BASE_URL>/api/v1/public/meta-tracking/config)` with an `AbortController` timeout of 3,000 ms. Any error, non-2xx, or timeout resolves to `{ enabled: false, pixel_id: null }` (4.6).
- When `enabled` is true, `loadPixel(pixelId)` runs the standard `fbq` stub (queue function) and appends `https://connect.facebook.net/en_US/fbevents.js` as an async script once per load (guard on `window.fbq`/a module flag) (4.3). `fbq('init', pixelId)` then `fbq('track', 'PageView')` fire exactly once (4.4). `script.onerror` is swallowed so the site keeps working (4.7).
- `trackViewContent(name, category)` calls `fbq('track', 'ViewContent', { content_name, content_category })`, guarded to fire once per distinct plan per page load.
- `trackLead({ eventId, contentName, contentCategory })` awaits the config promise (bounded by the same 3 s), then, if enabled, checks `sessionStorage['cc_lead_fired:' + eventId]`; if absent, it sets the key and calls `fbq('track', 'Lead', { content_name, content_category }, { eventID: eventId })` (6.2, 6.6). If `sessionStorage` is unavailable it falls back to an in-memory `Set` for the page load.
- No parameter other than the Lead `eventID` is derived from a booking, and none is a name, phone, email, or reference (4.9). The URL is never modified.

**Where events fire.** The site has no standalone plan pages: plans are chosen inside `BookingWizard.tsx`. Therefore:

- **PageView**: `initTracking()` on every page.
- **ViewContent**: in `BookingWizard.tsx`, a `useEffect` keyed on `draft.plan?.id` calls `trackViewContent(plan name, plan category)` when a plan is selected or pre-selected. The implementer must confirm the public `Plan` type in `lib/api.ts` exposes a category field; if it does not, use the constant `"Private Theatre"` for `content_category` and note it in the PR. The server-side plan category uses the same rule so browser and server stay consistent.
- **Lead**: in `submit()` in `BookingWizard.tsx`, immediately after `publicApi.createBooking(...)` resolves and before `setResult(res)`: `void trackLead({ eventId: res.event_id, ... })`. Because it sits after the awaited call, an `ApiError` (any 4xx/5xx, including `409`) jumps to the `catch` and fires nothing (6.3). A re-render or page refresh cannot re-fire it because of the sessionStorage guard (6.6).
- **Attribution in the request**: `submit()` adds `attribution: getAttributionPayload()` to the body (omitted when `null`). `BookingCreate` in `lib/api.ts` gets an optional `attribution` property and `BookingResult` gets `event_id: string`.

**Bundle impact.** Estimated added code is about 2 to 3 KB gzipped (touch store, loader, config fetch). There are no new npm dependencies. The Meta script is loaded from `connect.facebook.net` at runtime and is excluded from the 150 KB budget (4.8). The Pixel_Loader code is imported by the wizard only for `trackLead`/`trackViewContent`/`getAttributionPayload`, so it adds no heavy transitive imports. The implementer measures the gzipped booking page bundle before and after and records both in the PR.

**Privacy policy.** `pages/privacy-policy.astro` gets a new section, "Advertising and measurement", stating that Meta Pixel, cookies (`_fbp`, `_fbc`), and server-side event reporting to Meta are used for advertising measurement, that hashed contact details and technical data (IP address, browser) may be shared with Meta for this purpose, and how to contact the business to ask questions. No consent banner is added (20.1, 20.2).

### 11. Admin UI

**Navigation.** Today `AppLayout.tsx` is a flat row of `NavLink`s. Add the minimum grouping: a new `SettingsMenu` component rendered only when `user?.role === 'admin'`. It uses a native `<details>`/`<summary>` popover (no new dependency, keyboard accessible, works on 360 px) labelled "Settings". Inside, a non-link group label "Marketing & Integrations" followed by a link "Meta Ads Tracking" to `/settings/meta-ads`. Existing links stay where they are, so no current navigation changes. Non-admins do not see the menu (2.4).

**Route.** In `router.tsx` add:

```tsx
{
  path: 'settings/meta-ads',
  element: (
    <ProtectedRoute requiredRole="admin">
      <MetaTrackingPage />
    </ProtectedRoute>
  ),
},
```

`ProtectedRoute requiredRole="admin"` is the same mechanism used for Analytics and Catalog, so a direct visit by a non-admin redirects to the default page (2.5). The admin `index.html` already carries `noindex` (14.12); the implementer confirms it.

**Feature folder** `apps/admin/src/features/meta-tracking/`:

| File | Purpose |
|---|---|
| `MetaTrackingPage.tsx` | Page shell with three tabs: Overview, Configuration, Event Monitoring (buttons with `role="tab"`; the tab is kept in the URL hash or query so links such as "exhausted events" can deep-link) |
| `OverviewTab.tsx` | Metric cards (single column below `sm`, grid above), status chips ("Pixel configured", "CAPI configured"), Exhausted warning with a link to the filtered list |
| `ConfigurationTab.tsx` | react-hook-form + zod form, Save, Test Connection |
| `EventsTab.tsx` | Filters, pagination, bulk retry with confirm dialog; stacked cards under 768 px, table at `md` and above |
| `EventDetail.tsx` | Payload (hashed), attempts, last error and response, timestamps, Exhausted marker, Retry button |
| `useMetaTracking.ts` | TanStack Query hooks and mutations (`useMetaSettings`, `useSaveMetaSettings`, `useTestConnection`, `useMetaOverview`, `useMetaEvents`, `useRetryEvent`, `useRetryEligible`) |
| `meta-tracking-schema.ts` | zod schema mirroring the API rules (digits-only IDs, `^v\d+\.\d+$`, token optional) |

Form behaviour:

- When `access_token_set` is true the token input is empty, optional, and shows the placeholder `•••• •••• abcd` built from the hint (14.5). The mutation payload includes `access_token` only when the field is non-empty (`dirtyFields` check) (14.6).
- Test Connection calls `POST /test-connection` and shows `ok` or the Safe_Response message inline without resetting the form (14.7, 14.8). It tests the saved settings, so the UI disables the button while the form is dirty with the label "Save first to test".
- All controls use full-width inputs, 44 px touch targets, and no horizontal scroll at 360 px (14.11).
- The events list uses `keepPreviousData`-style pagination with the filter state in `useState` (local state only, no global store). An empty result renders an empty-state message (16.9). Bulk retry opens a confirm dialog showing the count from `retry-eligible-count` before calling the POST (17.9).
- TypeScript strict. Types come from the regenerated `schema.ts` (`openapi-typescript`).

### 12. Documentation (`docs/META_TRACKING.md`) outline

1. Overview and event table (what fires from browser vs server)
2. Create a Meta Pixel and find the Pixel ID / Dataset ID
3. Generate a Conversions API access token in Events Manager
4. Generate `APP_ENCRYPTION_KEY`, set env vars, back the key up, rotate it
5. Install the delivery job (cron line and systemd timer alternative), check `/var/log/cc/meta.log`
6. Configure the admin screen (fields, Test Event Code, enabling steps, Test Connection)
7. Verify each event in Meta Test Events: PageView, ViewContent, Lead (browser plus server, deduplicated), BookingConfirmed, Purchase
8. Deduplication and Event IDs (`lead-{id}`, `confirmed-{id}`, `purchase-{payment_id}`)
9. Manual steps in Meta Business Manager (mark BookingConfirmed and Purchase as optimisation events or custom conversions, verify the domain, check Aggregated Event Measurement priorities)
10. Disable and re-enable behaviour (no events created while disabled, no back-fill)
11. Token rotation
12. Troubleshooting: failed, exhausted, missing events, token errors, events older than 7 days rejected by Meta, `attempt_count` and retry guidance
13. Privacy and data handling summary; IP/User-Agent retention note
14. Rollout and rollback checklist (copied from this design)

## Data Models

### Migration `0024_create_meta_tracking_tables.py`

`revision = "0024"`, `down_revision = "0023"`. Creates all four tables in one revision; `downgrade()` drops them in reverse order. Names follow the explicit-constraint-name rule.

#### `meta_settings` (single row)

| Column | Type | Notes |
|---|---|---|
| `id` | smallint PK | `CHECK (id = 1)` named `ck_meta_settings_singleton` |
| `enabled` | boolean not null default false | |
| `browser_tracking_enabled` | boolean not null default true | |
| `server_tracking_enabled` | boolean not null default true | |
| `pixel_id` | text null | digits only, enforced by schema and `CHECK (pixel_id ~ '^[0-9]{1,32}$')` `ck_meta_settings_pixel_id` |
| `dataset_id` | text null | same pattern, `ck_meta_settings_dataset_id` |
| `graph_api_version` | text not null | `CHECK (graph_api_version ~ '^v[0-9]+\.[0-9]+$')` `ck_meta_settings_api_version` |
| `test_event_code` | text null | |
| `access_token_encrypted` | text null | Fernet token; never returned |
| `access_token_last4` | text null | at most 4 characters, `CHECK (char_length(access_token_last4) <= 4)` |
| `updated_at` | timestamptz not null default now() | |
| `updated_by_user_id` | bigint null | `fk_meta_settings_updated_by_user_id` -> `users.id` `ON DELETE SET NULL` |

The service uses an upsert on `id = 1`. No row means disabled.

#### `meta_events` (outbox)

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity PK | |
| `event_name` | text not null | `CHECK (event_name IN ('Lead','BookingConfirmed','Purchase'))` `ck_meta_events_event_name` |
| `event_id` | text not null | |
| `booking_id` | bigint null | `fk_meta_events_booking_id` -> `bookings.id` `ON DELETE SET NULL` (history survives a booking delete) |
| `payment_id` | bigint null | `fk_meta_events_payment_id` -> `payments.id` `ON DELETE SET NULL` |
| `booking_reference` | text null | denormalised so the monitor and logs keep a safe reference after a delete |
| `source` | text not null default 'server' | `CHECK (source = 'server')` `ck_meta_events_source` |
| `status` | text not null default 'pending' | `CHECK (status IN ('pending','processing','sent','failed'))` `ck_meta_events_status` |
| `payload` | jsonb not null | whitelisted event, hashed identifiers (plus IP/UA/fbp/fbc, which Meta requires unhashed) |
| `event_time` | timestamptz not null | |
| `attempt_count` | integer not null default 0 | `CHECK (attempt_count >= 0)` `ck_meta_events_attempt_count` |
| `next_attempt_at` | timestamptz not null default now() | |
| `claimed_at` | timestamptz null | |
| `last_attempt_at` | timestamptz null | |
| `sent_at` | timestamptz null | |
| `last_http_status` | smallint null | |
| `last_error` | text null | Safe_Response, max 2,000 chars |
| `last_response` | text null | Safe_Response, max 2,000 chars |
| `created_at` | timestamptz not null default now() | |

Constraints and indexes (explicit names):

- `uq_meta_events_event_name_event_id` UNIQUE `(event_name, event_id)` (10.1)
- `ix_meta_events_status_next_attempt` on `(status, next_attempt_at)` (claim query and stale recovery)
- `ix_meta_events_event_name` on `(event_name)`
- `ix_meta_events_booking_id` on `(booking_id)`
- `ix_meta_events_created_at_id` on `(created_at DESC, id DESC)` (list sort and pagination)

`source` is `server` for every row. The browser half of a Lead is not stored; it shares `event_id` so Meta deduplicates. The admin API derives `channel = 'browser+server'` for `Lead` rows and `'server'` for others, which is the "informational derived marker" of requirement 16.8.

#### `booking_attributions` (one-to-one with `bookings`)

| Column | Type | Notes |
|---|---|---|
| `booking_id` | bigint PK | `fk_booking_attributions_booking_id` -> `bookings.id` `ON DELETE CASCADE` |
| `first_touch` | jsonb null | validated `TouchIn` dump |
| `last_touch` | jsonb null | validated `TouchIn` dump |
| `fbp` | text null | max 200 |
| `fbc` | text null | max 700 |
| `event_source_url` | text null | query string and fragment stripped |
| `client_ip` | text null | max 45 characters |
| `user_agent` | text null | truncated to 512 |
| `created_at` | timestamptz not null default now() | |

Why a table rather than columns on `bookings`: the `bookings` table is already wide and is read by many queries; attribution is written once, read rarely, and is optional. A separate table keeps `bookings` unchanged, makes the "website vs staff" marker a simple existence check, and cleanly isolates IP and User-Agent for any future retention purge. The row is inserted for **every** website booking, even when the client sent no attribution (all fields null, IP and User-Agent still stored), regardless of whether the integration is enabled (7.5). Staff bookings never get a row (7.8).

#### `meta_audit_log`

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity PK | |
| `admin_user_id` | bigint null | `fk_meta_audit_log_admin_user_id` -> `users.id` `ON DELETE SET NULL` |
| `action` | text not null | `CHECK (action IN ('settings_updated','event_retried','bulk_retry'))` `ck_meta_audit_log_action` |
| `details` | jsonb not null default '{}' | field names, counts, event ids, flags only; never values or tokens |
| `created_at` | timestamptz not null default now() | |

`booking_events` is booking-scoped and has a CHECK on event types, so it is not reused for admin settings changes.

### Configuration (`core/config.py` and `.env.example`)

```python
APP_ENCRYPTION_KEY: str = ""
META_DEFAULT_GRAPH_API_VERSION: str = "v21.0"   # verify against Meta docs at implementation time
META_REQUEST_TIMEOUT_SECONDS: int = 10          # hard-capped at 10 in the client
META_BATCH_SIZE: int = 20
META_MAX_ATTEMPTS: int = 8
META_BACKOFF_BASE_SECONDS: int = 60
META_BACKOFF_CAP_SECONDS: int = 21600
META_STALE_SECONDS: int = 600
META_BULK_RETRY_LIMIT: int = 200
```

`.env.example` additions (new section `# --- Meta Ads tracking ---`):

```
# --- Meta Ads tracking (Pixel + Conversions API) ---
# Fernet key used to encrypt the Meta access token at rest. Generate with:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Back this up with your other secrets. Changing it requires re-entering the token.
APP_ENCRYPTION_KEY=
# Default Graph API version used when settings are first saved (verify current version in Meta docs).
META_DEFAULT_GRAPH_API_VERSION=v21.0
META_REQUEST_TIMEOUT_SECONDS=10
META_BATCH_SIZE=20
META_MAX_ATTEMPTS=8
META_BACKOFF_BASE_SECONDS=60
META_BACKOFF_CAP_SECONDS=21600
META_STALE_SECONDS=600
META_BULK_RETRY_LIMIT=200
```

The Compose `api` service already loads the env file, so no Compose change is required. Memory: the delivery job runs inside the existing API container via `docker compose exec`, as a short-lived process, so no new idle container is added.

## Error Handling

| Situation | Behaviour | Requirement |
|---|---|---|
| Outbox insert raises (payload bug, DB error) | Savepoint rolls back; error code logged; booking/accept/payment commits normally | 6.7, 11.5, 22.16 |
| Unique violation on `(event_name, event_id)` | `ON DELETE`-free no-op via `ON CONFLICT DO NOTHING`; nothing raised | 10.2 |
| Integration disabled / server tracking off / no settings row | Emitter returns before any insert; job does nothing; rows preserved | 11.7, 11.8, 18.x |
| Meta unreachable / slow | Never in the request path; job sets `pending` with backoff | 11.6, 19.1 |
| Meta 429 / 5xx / timeout / network error | `pending`, `attempt_count+1`, backoff; `failed` (Exhausted) at `META_MAX_ATTEMPTS` | 12.4, 12.6 |
| Meta 4xx (not 408/429), e.g. invalid token | `failed` with Safe_Response; admin fixes config and retries | 12.5 |
| Token cannot be decrypted | Job logs `token_decrypt_failed`, leaves rows unchanged, exit 1 | 1.5 |
| Missing/invalid `APP_ENCRYPTION_KEY` on token save | `422`, stored token unchanged | 1.4 |
| Process killed mid-delivery | Row stays `processing`; stale recovery returns it to `pending` after `META_STALE_SECONDS`; same `event_id` so Meta dedupes a possible double send | 12.7, 19.5 |
| Late finisher after stale recovery | Result UPDATE is guarded by `claimed_at`; zero rows updated; ignored | 10.6 |
| Retry on `sent` / `processing` | `409 meta_event_not_retryable` | 17.3, 17.4 |
| Malformed or oversized attribution | Discarded; booking still created | 7.4 |
| Bad pixel ID or API version | `422` | 14.9, 14.10 |
| Browser config fetch fails or times out (3 s) | No Meta script; page works | 4.6 |
| Meta script blocked or fails to load | Swallowed; booking flow unaffected | 4.7 |
| `localStorage`/`sessionStorage`/cookies unavailable | No attribution, in-memory Lead guard; no exceptions | 5.8 |
| Anonymous / staff on admin Meta routes | `401` / `403` | 2.2, 2.3 |

Errors from the API use the standard `{ "error": { "code", "message" } }` envelope. New error codes: `meta_event_not_retryable` (409), `meta_settings_invalid` (422), `meta_encryption_unavailable` (422).

Logging: structured JSON to stdout via the existing `get_logger`. Allowed fields for tracking logs are `event_name`, `event_id`, `booking_reference`, `status`, `attempt_count`, `http_status`, `error_code`. Never logged: token, ciphertext, IP, User-Agent, phone, email, name, raw Meta response bodies (only Safe_Response, and only in the DB, not in logs).

## Security and Privacy Notes

- The token is accepted only by `PUT /settings`, stored only as Fernet ciphertext, decrypted only inside the job and `test-connection`, and sent only in the HTTPS request to `graph.facebook.com`. No response model has a token field.
- Customer phone and email are hashed with SHA-256 per Meta's normalisation rules before storage in `meta_events.payload`. Raw phone and email stay in `bookings` only.
- IP and User-Agent are stored in `booking_attributions` and in the payload snapshot because Meta requires them unhashed for matching. The admin detail view masks them. A retention policy for `client_ip` and `user_agent` is out of scope but noted in the docs as a follow-up.
- CORS and origin checks: `PUT`, `POST` admin routes inherit the existing origin/cookie protections. The public config route is read-only.
- Customer-site JavaScript contains only the public pixel ID (fetched at runtime), never the token or dataset ID.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

Property-based testing (Hypothesis on the API, plain Vitest loops over generated inputs on the web) is used for the pure logic: payload building, hashing/normalisation, redaction, backoff, classification, ID derivation, and attribution parsing. Database, concurrency, access-control, and UI behaviours are covered with example-based and integration tests instead, as listed in the Testing Strategy.

### Property 1: Normalised identifier hashing

For any phone string and any email string, `build_event` emits `ph` only when the normalised phone (digits only, country code `91` added to 10-digit Indian numbers) has 10 to 15 digits, and the value is the lowercase-hex SHA-256 of that normalised string; it emits `em` only when the trimmed, lowercased email has a non-empty local part and domain, and the value is the SHA-256 of that string; in every other case the field is absent. No raw phone or email text appears anywhere in the serialised event.

**Validates: Requirements 13.2, 13.3, 13.4, 13.5, 20.5, 16.6**

### Property 2: Payload whitelist and shape

For any `PayloadInput` (including inputs with extra, hostile, or oversized values in unrelated fields), the built event has top-level keys drawn only from `{event_name, event_time, event_id, action_source, event_source_url, user_data, custom_data}`, `user_data` keys only from `{ph, em, client_ip_address, client_user_agent, fbp, fbc}`, and `custom_data` keys only from `{value, currency, content_name, content_category, content_type}`; `action_source` equals `"website"`; and `event_id` equals the input `event_id`.

**Validates: Requirements 13.1, 13.2, 13.7, 13.8, 13.9, 10.8**

### Property 3: Payload builder purity and URL sanitisation

For any `PayloadInput`, calling `build_event` twice yields equal results, and for any `event_source_url` containing a query string or fragment, the emitted `event_source_url` contains neither.

**Validates: Requirements 13.13, 13.7, 5.1**

### Property 4: Money value derivation

For any non-negative `value_paise` and any event name, BookingConfirmed and Purchase events carry `custom_data.value == value_paise / 100` and `currency == "INR"`, and Lead events carry neither `value` nor `currency`.

**Validates: Requirements 6.9, 8.2, 9.2**

### Property 5: Event ID derivation

For any positive integer `n`, `lead_event_id(n) == f"lead-{n}"`, `confirmed_event_id(n) == f"confirmed-{n}"`, and `purchase_event_id(n) == f"purchase-{n}"`; and for any two distinct `(event_name, n)` pairs the derived keys `(event_name, event_id)` are distinct.

**Validates: Requirements 10.4, 6.5, 8.1, 9.1**

### Property 6: Safe_Response redaction

For any text and any non-empty secret that occurs in it, `to_safe_response(text, [secret])` does not contain the secret, contains no `access_token=` value, and has length at most 2,000; and applying it twice gives the same result as applying it once.

**Validates: Requirements 1.10, 13.14, 14.8, 14.7**

### Property 7: Backoff schedule

For any `base >= 1`, `cap >= base`, and attempt counts `a < b` (both at least 1), `backoff_seconds(a) <= backoff_seconds(b)`, every value is between `base` and `cap` inclusive, and `backoff_seconds(a) == min(cap, base * 2**(a-1))`.

**Validates: Requirements 12.4, A6**

### Property 8: Outcome classification

For any HTTP status code from 100 to 599 and any network-error kind, the classifier returns success exactly for 2xx, transient exactly for timeout/network errors, 408, 429, and 5xx, and permanent for every other 4xx; the three categories are mutually exclusive and cover all inputs.

**Validates: Requirements 12.3, 12.4, 12.5**

### Property 9: Delivery state machine

For any sequence of Meta outcomes applied to an Outbox_Event starting as `pending`, the status after each step follows the table in the Delivery job section: success gives `sent` and no further sends occur; a transient outcome gives `pending` until `attempt_count` reaches `META_MAX_ATTEMPTS` and then `failed` (Exhausted); a permanent outcome gives `failed`; `attempt_count` never decreases within a retry cycle; and `event_id` and `payload` never change.

**Validates: Requirements 12.3, 12.4, 12.5, 12.6, 12.13, 10.5**

### Property 10: Lenient attribution parsing

For any JSON value supplied as `attribution` (valid, malformed, wrong-typed, or oversized), `BookingCreate` validation never fails because of it: a valid in-limit value is retained with all string fields within their maximum lengths, and any other value yields `attribution is None`.

**Validates: Requirements 7.1, 7.4**

### Property 11: First-touch immutability and last-touch replacement

For any sequence of page loads with arbitrary query strings, the stored first-touch record equals the record created by the first load and never changes afterwards, and after any load that carries `fbclid` or a `utm_*` parameter the stored last-touch record reflects that load; loads without campaign parameters leave last-touch unchanged.

**Validates: Requirements 5.2, 5.3, 5.4**

### Property 12: `_fbc` derivation

For any `fbclid` string and first-seen timestamp, when no `_fbc` cookie exists the derived value equals `fb.1.<first_seen_ms>.<fbclid>`, and re-seeing the same `fbclid` later reuses the original first-seen timestamp; when an `_fbc` cookie exists it is used unchanged.

**Validates: Requirements 5.5**

### Property 13: Stored touch data contains no personal identifiers

For any query string, referrer, and URL (including ones containing names, phone numbers, or e-mail addresses in the query string), the persisted touch records contain no query-string content other than `fbclid` and the five `utm_*` values, and `landing_url` and `referrer` contain no `?` or `#`.

**Validates: Requirements 5.1, 5.9, 4.9**

### Property 14: Tracking never throws when browser APIs are unavailable

For any combination of unavailable `localStorage`, `sessionStorage`, cookie access, and failing or timing-out config fetch, `initTracking`, `getAttributionPayload`, `trackViewContent`, and `trackLead` complete without throwing and fire no Meta call when the config is not enabled.

**Validates: Requirements 4.2, 4.6, 4.7, 5.8, 18.1**

### Property 15: Lead fires at most once per event ID

For any sequence of `trackLead` calls with arbitrary repeated and distinct `event_id` values while the config is enabled, the number of `fbq('track','Lead')` calls for each distinct `event_id` is exactly 1, each carrying that `event_id` as `eventID`.

**Validates: Requirements 6.2, 6.6**

### Property 16: Token never exposed

For any settings update containing an arbitrary token string, no admin or public response body, audit row, outbox row, log record, or error message produced by the operation contains the token (plaintext) or the stored ciphertext, and the encrypt/decrypt round trip returns the original token while the stored value differs from it.

**Validates: Requirements 1.2, 1.6, 1.7, 1.10, 11.2, 14.13**

### Property 17: Emitter idempotence

For any business entity, invoking the corresponding emitter any number of times (sequentially or concurrently) leaves exactly one `meta_events` row for its `(event_name, event_id)`, with unchanged payload and `event_id`.

**Validates: Requirements 10.1, 10.2, 10.7, 8.3, 9.8, 22.12**

### Property 18: Purchase value equals the payment, not the booking

For any website booking and any sequence of positive payments recorded against it, exactly one Purchase row exists per payment id, each with `value == amount_paise / 100`; negative and zero amounts create no row; and staff bookings create no row for any payment.

**Validates: Requirements 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7**

### Property 19: Staff and failed operations create no events

For any staff-created booking, any rejected enquiry (validation or slot conflict), and any accept rejected for insufficient advance, the `meta_events` table gains no row.

**Validates: Requirements 6.4, 8.4, 8.6, 9.5**

## Testing Strategy

Dual approach: unit and example tests for specific behaviour and error conditions, property tests (minimum 100 iterations each, Hypothesis on the API and generated-input loops in Vitest) for the properties above. Each property test carries the tag comment `Feature: meta-ads-conversion-tracking, Property N: <title>`. The API suite runs on real PostgreSQL via the existing testcontainers fixtures. Hypothesis is already a dev dependency; the web package has no `fast-check`, so web properties use seeded generators written in the test file (no new dependency).

### Mapping to Requirement 22

| Req 22 item | Test | Type |
|---|---|---|
| 22.2 Pixel on/off config | `test_public_config_disabled_and_enabled`; browser-off and no-pixel variants; `Cache-Control` max-age <= 60 | Integration |
| 22.3 Lead on enquiry | `test_enquiry_creates_one_lead_with_matching_event_id` | Integration |
| 22.4 No event on 409/422 | `test_failed_enquiry_creates_no_event` | Integration, Property 19 |
| 22.5 Staff booking excluded | `test_staff_booking_create_accept_payment_no_events` | Integration, Property 19 |
| 22.6 First accept | `test_first_accept_creates_confirmed_with_total` | Integration |
| 22.7 Re-accept | `test_accept_reject_accept_one_confirmed` (also expire -> review -> accept, cancel paths) | Integration, Property 17 |
| 22.8 Insufficient advance | `test_accept_without_advance_creates_no_event` | Integration, Property 19 |
| 22.9, 22.10, 22.11 Purchase | `test_purchase_value_is_payment_amount`, `test_two_payments_two_purchases`, `test_reversal_creates_no_purchase` | Integration, Property 18 |
| 22.12 Concurrent emit | `test_concurrent_emit_single_row` (two threads, two sessions) | Integration, Property 17 |
| 22.13 Concurrent jobs | `test_two_delivery_runs_send_each_event_once` (fake client counts calls per `event_id`) | Integration |
| 22.14 Queue processing | Parametrised success, timeout, 429, 5xx (growing `next_attempt_at`), 4xx -> failed, attempt 8 -> Exhausted | Unit + Integration, Properties 7, 8, 9 |
| 22.15 Stale recovery | `test_stale_processing_recovered_fresh_untouched` | Integration |
| 22.16 Emit failure isolation | Monkeypatch `build_event` to raise; booking, accept, and payment still commit | Integration |
| 22.17 Meta outage | Fake client raising `URLError`; request outcomes unchanged and no Meta call in request path | Integration |
| 22.18 Retry | failed -> pending same id; sent and processing -> 409; bulk touches only eligible; no new rows | Integration |
| 22.19 Permissions | Parametrised over every admin Meta route: 401 anonymous, 403 staff, 200 admin | Integration |
| 22.20 Token security | Round trip, ciphertext differs, scan responses, captured logs, outbox rows, audit rows, error bodies; replace and keep semantics | Integration, Property 16 |
| 22.21 Payload builder | Hypothesis over phone/email/notes/name | Unit, Properties 1, 2, 3, 4 |
| 22.22 `test_event_code` | Fake `urllib` opener captures the body with and without a code | Unit |
| 22.23 Attribution persistence | First/last touch stored, malformed discarded, IP and User-Agent stored, row exists with integration disabled | Integration, Property 10 |
| 22.24 Disabled behaviour | No rows created, job makes zero Meta calls, rows preserved, re-enable does not back-fill | Integration |
| 22.25 Web: pixel and Lead | Vitest with jsdom and a stubbed `fetch`/`fbq`: PageView once, ViewContent name and category, disabled = no script, Lead only on success with returned id, no second Lead, config failure leaves page working | Unit, Properties 14, 15 |
| 22.26 Web: touch store | First touch kept, last touch replaced, `_fbc` derived, storage unavailable does not throw | Unit, Properties 11, 12, 13 |
| 22.27 Admin: UI | Token field masked and omitted when untouched, nav hidden for non-admins, filters and pagination, retry confirmation, Exhausted warning | Unit (Testing Library) |
| 22.28 Gate | `ruff`, `pytest`, `eslint`, `vitest` all pass | CI/local |

Additional example tests: migration upgrade/downgrade (`0023 <-> 0024`) creates the named constraints and indexes; settings validation (`422` for bad pixel ID, bad version, missing key); `Test Connection` returns a Safe_Response on failure; `GET /events` filter combinations, `q` wildcard escaping, and stable sort; the event detail view masks IP/User-Agent.

Fakes: `get_meta_client()` is monkeypatched with a `FakeMetaClient` that records calls and returns scripted `MetaResult`s. The network is never touched in tests. `APP_ENCRYPTION_KEY` is set from `Fernet.generate_key()` in a fixture.

## Rollout and Rollback

Rollout:

1. Merge with the integration disabled by default (no `meta_settings` row). The migration is additive, so it is safe to apply first. Nothing changes for customers: the emitter returns immediately and the pixel never loads.
2. Deploy the API image, run `alembic upgrade head` (to `0024`).
3. Generate `APP_ENCRYPTION_KEY`, add it and the `META_*` variables to the server `.env`, restart the API, and back the key up.
4. Install the cron line from `deploy/cron/crontab` (`crontab deploy/cron/crontab`) and confirm `/var/log/cc/meta.log` shows the job running with `meta_delivery_skipped reason=disabled`.
5. Deploy the admin panel and customer site (Cloudflare Pages).
6. In the admin screen: enter Pixel ID, token, and dataset ID; set a Test Event Code; save; run Test Connection; enable.
7. Place a test enquiry, accept it, and record a payment; verify Lead, BookingConfirmed, and Purchase in Meta Test Events (browser and server Lead deduplicated).
8. Clear the Test Event Code to go live. Complete the Meta Business Manager steps in the docs.

Rollback:

- **Soft rollback (preferred):** toggle "Enable integration" off in the admin screen. Within about 60 s the site stops loading the pixel, the emitter stops creating rows, and the job stops sending. All existing rows and attribution data are kept (11.9).
- **Operational:** comment out the cron line to stop deliveries without a deploy.
- **Code rollback:** redeploy the previous API and sites. The new tables are inert and can stay. The older API ignores the additional `attribution` field only if the site still sends it, so roll back the customer site first, or keep the old API tolerant (Pydantic ignores unknown fields on `BookingCreate`).
- **Schema rollback:** `alembic downgrade 0023` drops the four new tables. This loses outbox history and stored attribution, so it requires explicit confirmation and a fresh `pg_dump` first.

## Open Items for Implementation

- Verify the current Graph API version and the Conversions API field names against Meta's official documentation, and update `META_DEFAULT_GRAPH_API_VERSION` and the docs accordingly.
- Verify the public `Plan` type exposes a category; otherwise use the documented constant.
- Confirm the uvicorn `--forwarded-allow-ips` setting in `deploy/docker-compose.yml` still limits trust to the Caddy network.
- Measure the booking page gzipped bundle before and after and record it in the PR.
- Re-confirm the pinned `cryptography` version installs cleanly in the API `Dockerfile` base image.
