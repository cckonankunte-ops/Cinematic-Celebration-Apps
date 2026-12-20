# Operations Runbook (VPS / Staging + Production)

Quick, copy-paste reference for common operational tasks on the VPS. All
commands assume you are logged in as the `deploy` user. If the console shows
`root@...`, switch first:

```bash
sudo su - deploy
```

Everything below runs from the `deploy/` directory and **must** include
`--env-file ../.env` (the `.env` lives at the repo root, not in `deploy/`).
Without it, compose uses wrong/default credentials.

```bash
cd ~/Cinematic-Celebration-Apps/deploy
```

---

## 1. Reset / set a user's password

Passwords are argon2 hashes — you cannot set them with plain SQL. Use the app's
own hashing via a one-off Python snippet inside the running `api` container.

> Preferred: do this from the admin panel (Staff page -> Reset password). Use
> the command below only when the UI isn't available.

Edit `username` and `new_password`, then paste the **whole block** (the line
breaks matter — Python is indentation-sensitive, do not collapse it to one line):

```bash
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env exec -T api python - <<'PY'
from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models.user import User
from sqlalchemy import select

username = "sanjay_admin"
new_password = "cck_2025"

with SessionLocal() as db:
    user = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if user is None:
        print(f"NO SUCH USER: {username}")
    else:
        user.password_hash = hash_password(new_password)
        if hasattr(user, "must_reset_password"):
            user.must_reset_password = False
        db.commit()
        print(f"OK: password updated for {username}")
PY
```

Expected output: `OK: password updated for sanjay_admin`.
If you see `NO SUCH USER`, list the exact usernames:

```bash
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env exec -T postgres psql -U cinematic -d cinematic -c "SELECT username FROM users ORDER BY username;"
```

---

## 2. Seed / recreate the owner admin

Creates (or leaves intact) the owner admin + base locations. Idempotent for the
admin user.

```bash
cd ~/Cinematic-Celebration-Apps/deploy && \
  SEED_ADMIN_USERNAME=owner SEED_ADMIN_PASSWORD='Cinematic@2025' \
  docker compose --env-file ../.env run --rm \
    -e SEED_ADMIN_USERNAME -e SEED_ADMIN_PASSWORD \
    api python -m app.jobs.seed_min
```

> Known issue: if the catalog already has multiple plans, `seed_min` may raise
> `MultipleResultsFound` after creating the admin. The admin is created first,
> so the reset still succeeds. Tracked in FUTURE_WORK.md.

---

## 3. Role cleanup (collapse legacy roles to admin/staff)

Only needed once, on a DB migrated before the role-mapping fix. Repoint users
off the legacy role rows, then delete the now-empty rows (FK is
`ON DELETE RESTRICT`, so order matters). Confirm the IDs first:

```bash
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env exec -T postgres psql -U cinematic -d cinematic -c "SELECT id, name FROM user_roles ORDER BY id;"
```

Then (adjust IDs if they differ):

```bash
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env exec -T postgres psql -U cinematic -d cinematic <<'SQL'
BEGIN;
UPDATE users SET role_id = 2 WHERE role_id = 1;  -- super admin -> admin
UPDATE users SET role_id = 4 WHERE role_id = 3;  -- manager -> staff
DELETE FROM user_roles WHERE id IN (1, 3);
SELECT ur.id, ur.name, count(u.id) AS users
FROM user_roles ur
LEFT JOIN users u ON u.role_id = ur.id
GROUP BY ur.id, ur.name
ORDER BY ur.id;
COMMIT;
SQL
```

---

## 4. Container status & health

```bash
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env ps
curl -sk https://142.93.208.192.sslip.io/healthz
```

Logs:

```bash
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env logs --tail=50 api
```

---

## 5. Deploy latest code

```bash
cd ~/Cinematic-Celebration-Apps && git pull
cd deploy && docker compose --env-file ../.env up -d --build api
```

Frontends (admin + web) auto-build on Cloudflare Pages on push to `main`.

---

## 6. Run the one-off jobs manually

```bash
# expire pending bookings (also runs every minute via cron)
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env exec -T api python -m app.jobs.expire_pending

# auto-close stale leads (daily via cron; does nothing while LEAD_AUTO_CLOSE_DAYS=0)
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env exec -T api python -m app.jobs.auto_close_leads
```

---

## 7. Read-only DB access (safe inspection)

```bash
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env exec -T postgres psql -U cinematic -d cinematic
```

Prefer the admin panel + API for any change to users, money, or bookings. Use
`psql` for read-only inspection only — never hand-edit those tables.

---

## 8. Lead CRM (lead-crm spec)

### Public endpoints (deliberately unauthenticated, rate-limited per IP)

These are the only public lead routes. They return just a token or a fixed
message, never lead data.

| Route | Limit | Used by |
|---|---|---|
| `POST /api/v1/public/leads` | 10/min | Booking wizard Step 1 (returns a lead token) |
| `POST /api/v1/public/enquiries` | 5/min | Homepage quick enquiry, Contact page form |
| `POST /api/v1/public/enquiry-codes` | 10/min | WhatsApp links (enquiry code + source, no personal data) |
| `POST /api/v1/public/contact` | 5/min | Legacy contact form; now saved as a `contact_form` lead |

Every `/api/v1/admin/leads/...` route needs a session with the `admin` or
`receptionist` role; receptionists see only their branch, and `staff` get 403.
`/api/v1/admin/leads/dashboard` is admin-only.

### Roles

| Role | Can do |
|---|---|
| `admin` | Everything, all branches |
| `staff` | Bookings, payments, time and cake sheets for their branch (no leads) |
| `receptionist` | Everything staff can do, plus Leads for their branch |

Migration `0025_add_receptionist_role` adds the role. Give it to people in
**Staff** (admin panel): pick the role and branch on their row. The change
applies when that person next logs in.

### Server settings (`.env`, not editable in the admin panel)

| Variable | Default | Meaning |
|---|---|---|
| `LEAD_RESPONSE_ALERT_MINUTES` | `10` | A new lead not contacted for this long is shown in red ("Not contacted · N min") and counted in the red nav badge |
| `LEAD_AUTO_CLOSE_DAYS` | `0` | `0` = never auto-close. Otherwise the daily job closes `new`/`contacted`/`follow_up` leads with no activity for this many days (and no future follow-up) as Lost / No response |

Change a value by editing `.env`, then `docker compose --env-file ../.env up -d api`.
The cron job reads `LEAD_AUTO_CLOSE_DAYS` on every run.

### Cron

Add the auto-close line to the host crontab (`crontab -e`), next to the
existing `expire_pending` line (`crontab -l` shows it). Copy that line's path
and log folder; only the job name, schedule and log file change. 21:30 UTC is
03:00 IST:

```cron
30 21 * * * cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env exec -T api python -m app.jobs.auto_close_leads >> <same log folder as expire_pending>/leads.log 2>&1
```

(`deploy/cron/crontab` holds the same schedule with a placeholder path.) It is
safe to install while `LEAD_AUTO_CLOSE_DAYS=0`: the job logs `closed=0` and exits.

### Deploying lead-crm (migration `0024`)

`0024_create_leads_crm` creates `leads`, `lead_activities`, `enquiry_codes`,
adds `locations.whatsapp_phone`, and copies `contact_leads` rows into leads
(`contact_leads` itself is left untouched). `0025_add_receptionist_role` adds
the receptionist role. `alembic upgrade head` applies both.

**Order matters: backend first, then merge.** Cloudflare Pages rebuilds the
admin and website as soon as `main` changes, and the new pages call the new
API. The new API works with the old pages, so deploy the API from the branch,
then merge the PR.

```bash
cd ~/Cinematic-Celebration-Apps
# 0. Note the current commit (for rollback) and check memory
git rev-parse --short HEAD
free -h
# 1. Backup first
cd deploy
docker compose --env-file ../.env exec -T postgres pg_dump -U cinematic -d cinematic -Fc > ~/pre_0024_$(date +%F).dump
ls -lh ~/pre_0024_*.dump
# 2. Get the branch and build the new image (old API keeps serving meanwhile)
cd .. && git fetch origin && git checkout feat/lead-crm && git pull --ff-only
cd deploy && docker compose --env-file ../.env build api
# 3. Migrate with the NEW image before it serves traffic (0024 + 0025)
docker compose --env-file ../.env run --rm api alembic upgrade head
docker compose --env-file ../.env run --rm api alembic current      # expect 0025 (head)
# 4. Switch the API to the new image
docker compose --env-file ../.env up -d api
# 5. Check
curl -fsS https://api.cinematiccelebration.in/healthz
docker compose --env-file ../.env logs --tail=30 api
docker compose --env-file ../.env exec -T postgres psql -U cinematic -d cinematic \
  -c "SELECT source, count(*) FROM leads GROUP BY 1;" \
  -c "SELECT name FROM user_roles ORDER BY id;"
# 6. Merge the PR on GitHub (Pages builds admin + web), then move the server to main
cd .. && git checkout main && git pull --ff-only
```

Roll back (if needed), before anyone is given the Receptionist role:

```bash
cd ~/Cinematic-Celebration-Apps/deploy
docker compose --env-file ../.env run --rm api alembic downgrade 0023   # drops lead tables + column
cd .. && git checkout <commit from step 0> && cd deploy
docker compose --env-file ../.env build api && docker compose --env-file ../.env up -d api
```

`0025`'s downgrade refuses while any user has the receptionist role (move them
back to staff first). Restoring the step-1 dump is the other way back.

### After deploy

- In **Staff**, change the people who handle enquiries to **Receptionist**.
  Until then only admins can open Leads.
- In **Catalog → Location settings**, set a **Branch WhatsApp number** for every
  branch. It is used for the website WhatsApp links and the "Send today's
  follow-ups" message. Without it the branch phone is used, and a landline
  written as `080 …` looks like a mobile number, so WhatsApp would open a chat
  that cannot be delivered.
- Logs contain only codes, ids and counts for leads (no phone, name or notes).

---

## 9. Online payments (Cashfree)

Customers pay the booking advance online; a confirmed payment accepts the
booking automatically. With no `PAYMENT_ACCOUNT_*` variables set, everything stays
on manual UPI exactly as before. Design: `.kiro/specs/cashfree-payments/design.md`.

### How it behaves

- The amount is the branch advance (Catalog, Advance rules), never less than
  `ONLINE_ADVANCE_MIN_PAISE` (Rs 500) and never more than the total.
- The slot is held `pending` for `GATEWAY_HOLD_MINUTES` (15) while the customer
  pays. A confirmed payment makes it `accepted` at once. If the hold plus
  `GATEWAY_GRACE_MINUTES` (10) pass with no payment, the cron job (every minute)
  asks Cashfree one last time, then expires it. It never expires a booking while a
  payment is in flight, when money is recorded on it, or when Cashfree cannot be
  reached.
- A customer can give a held slot up (**Cancel and choose another slot**), and
  starting a new booking in the same browser gives up the earlier hold. Both are
  done only when no money is recorded and Cashfree shows no payment under way; if
  Cashfree cannot be asked, nothing is released. A booking nobody comes back to is
  released by the cron job about `GATEWAY_HOLD_MINUTES` + `GATEWAY_GRACE_MINUTES`
  after it was made (25 minutes by default, although the customer's countdown is
  the 15-minute hold). Lower the grace to release abandoned slots sooner.
- If Cashfree is down when the customer submits, the booking falls back to the
  manual UPI flow (stays `pending`, staff accept it after seeing the money).
- Refunds are manual, in the Cashfree dashboard. There is no refund button.

### Server settings (`.env`)

| Variable | Meaning |
|---|---|
| `PAYMENT_ACCOUNT_<KEY>_PROVIDER` / `_ENV` / `_APP_ID` / `_SECRET_KEY` | One block per Cashfree account. `_ENV` is `sandbox` or `production`. |
| `PAYMENT_DEFAULT_ACCOUNT` | Account used by branches with no mapping. |
| `PAYMENT_BRANCH_ACCOUNTS` | `branch-slug:account,...` to give a branch its own account. |
| `PUBLIC_API_URL` / `PUBLIC_SITE_URL` | Public https addresses, no trailing slash. Checked at startup; the API refuses to start if they are malformed. |
| `GATEWAY_HOLD_MINUTES`, `GATEWAY_GRACE_MINUTES`, `ONLINE_ADVANCE_MIN_PAISE` | Timing and minimum amount. |

Secrets live only in `.env` on the server. Never put them in the database, git or
chat. The branch name is sent with every order, so each payment is tagged with its
branch in the Cashfree dashboard. An order remembers its account, so changing a
mapping never re-routes a payment already in progress.

### Cashfree dashboard setup (once per account)

1. Create the App ID and Secret Key (sandbox first, then production).
2. **Do not add a webhook endpoint.** Every order carries its own webhook address
   (`PUBLIC_API_URL/api/v1/webhooks/cashfree/<account>`). A dashboard endpoint as
   well makes Cashfree deliver each event several times.
3. Whitelist the website domains for checkout (`cinematiccelebration.in` and
   `www.cinematiccelebration.in`) if the dashboard asks for them.
4. Leave Cashfree's own order time limit at its default; the app sets each order's
   expiry itself.

### Going live

1. Back up the database (section 8 shows the `pg_dump` line), then deploy with the
   migrate-first flow: build, run `alembic upgrade head` with the new image (expect
   `0028`), then `up -d api`.
2. Set the production block in `.env` (`_ENV=production`, production keys) and
   `PUBLIC_API_URL` / `PUBLIC_SITE_URL`, then restart the API. Check
   `curl https://api.cinematiccelebration.in/healthz` after about 10 seconds.
3. Make one small real booking and pay it. Confirm: booking becomes `accepted`,
   one Cashfree row appears in its payment history, and the confirmation email
   arrives. Then refund it by hand in the dashboard and void the payment (below).
4. Rotate any key that was ever shared in chat or a file.

### Deploy commands (first release, migration `0028`)

Roll out in two stages so the risky part is small and reversible. Stage A ships the
code and the migration with no payment settings, so every booking stays manual and
nothing changes for customers. Stage B switches online payment on.

Stage A: deploy dark (on the droplet, `ssh deploy@142.93.208.192`)

```bash
cd ~/Cinematic-Celebration-Apps
git rev-parse --short HEAD           # note this commit, it is the rollback point
free -h
cd deploy
docker compose --env-file ../.env exec -T postgres pg_dump -U cinematic -d cinematic -Fc > ~/pre_0028_$(date +%F).dump
ls -lh ~/pre_0028_*.dump             # must be a real size, not 0
cd .. && git fetch origin && git checkout feat/cashfree-payments && git pull --ff-only
cd deploy && docker compose --env-file ../.env build api
docker compose --env-file ../.env run --rm api alembic upgrade head
docker compose --env-file ../.env run --rm api alembic current       # expect 0028 (head)
docker compose --env-file ../.env up -d api
sleep 10 && curl -fsS https://api.cinematiccelebration.in/healthz
docker compose --env-file ../.env logs --tail=30 api
```

Then merge the pull request on GitHub (Cloudflare Pages rebuilds the customer site and
admin), and move the server to `main`: `cd ~/Cinematic-Celebration-Apps && git checkout
main && git pull --ff-only`. The new site and admin work with the old API and the new
API works with the old site, so the order of these two does not matter.

Stage B: switch online payment on

1. In Cashfree, create a NEW production key pair and disable any older pair.
2. On the droplet add the production block to `~/Cinematic-Celebration-Apps/.env`
   (type the values on the server; never paste them into chat or git):

   ```
   PAYMENT_ACCOUNT_MAIN_PROVIDER=cashfree
   PAYMENT_ACCOUNT_MAIN_ENV=production
   PAYMENT_ACCOUNT_MAIN_APP_ID=<production App ID>
   PAYMENT_ACCOUNT_MAIN_SECRET_KEY=<production Secret Key>
   PAYMENT_DEFAULT_ACCOUNT=main
   PUBLIC_API_URL=https://api.cinematiccelebration.in
   PUBLIC_SITE_URL=https://cinematiccelebration.in
   ```

   Leave `GATEWAY_HOLD_MINUTES` and `GATEWAY_GRACE_MINUTES` out (the defaults are 15
   and 10). Do not copy the short test values used in a Codespace.
3. Restart and check the settings were read (prints names only, never secrets):

   ```bash
   cd ~/Cinematic-Celebration-Apps/deploy
   docker compose --env-file ../.env up -d --force-recreate api
   sleep 10 && curl -fsS https://api.cinematiccelebration.in/healthz
   docker compose --env-file ../.env exec -T api python -c "from app.core.payment_config import get_payment_config as g; c=g(); print(list(c.accounts), c.default_account)"
   ```

   Expect `['manual', 'main'] main`. If the API refuses to start, the log names the
   bad variable (usually a trailing slash in a URL).
4. Make one small real booking, pay it, and check it is `accepted` with one Cashfree
   row in its payment history. Refund it in Cashfree, then void the payment in admin
   and cancel the booking.

Code rollback: `git checkout <the noted commit>`, rebuild and `up -d api`. The
migration only adds columns and tables with defaults, so the old code runs on the
migrated database; no downgrade is needed. Restoring the `pre_0028` dump is the last
resort.

### Rolling back to manual

Remove (or comment out) the `PAYMENT_ACCOUNT_*` lines in `.env` and restart the
API. New bookings are manual again. Bookings already waiting on an online payment
are still checked, and a late payment on one is recorded and flagged (below).
Nothing needs to be migrated back.

### Refund by hand and void the entry

1. Open the booking in the admin panel. If it shows **Payment received that needs a
   refund**, or you simply need to refund, note the payment row (Cashfree online,
   with its reference).
2. In the Cashfree dashboard, find the payment by that reference and refund it.
3. Back in the booking, **Void** the payment (admin only) with a reason such as
   "refunded in Cashfree". The ledger then matches the money, and the warning goes.

### A payment arrives on an inactive booking

If a customer pays after their slot was released, the app records the money and
checks the slot: if it is still free the booking is reinstated and accepted
automatically; if not, the booking stays expired and shows the refund warning
(also written to the booking history as `payment_needs_refund`). Refund it as
above. A second online payment on an already-paid booking is flagged the same way.
The warning on an accepted booking stays while the paid total is above the
advance, so it can also show if the customer later pays the balance at the venue
before you have settled the extra payment.

### When something looks wrong

- Customer says they paid but the booking is pending: open the booking's status
  page (`/booking-status?token=...`); it asks Cashfree directly. The cron job also
  re-checks every minute, so it normally resolves itself within a minute or two.
- Check the API log for `payment_needs_refund`, `payment_amount_mismatch` and
  `webhook_success_not_confirmed` (JSON, one line each, never any card or UPI
  details).
- Webhook answers: 401 bad signature (wrong secret key for that account), 404
  unknown account or provider in the address, 503 Cashfree could not confirm yet
  (Cashfree retries by itself).

---

## 10. Meta server events (Conversions API)

The API sends Lead and Purchase to Meta from an outbox table (`meta_events`), via a
cron job. Owner steps (creating the token, Test Event Code, reading deduplication)
are in `docs/META_TRACKING.md`.

### Deploy (migration `0030`)

```bash
cd ~/Cinematic-Celebration-Apps && git pull && cd deploy
# 1. Back up first
docker compose --env-file ../.env exec -T postgres pg_dump -U cinematic -d cinematic -Fc > ~/pre_0030_$(date +%F).dump
ls -lh ~/pre_0030_*.dump             # must be a real size, not 0
# 2. Build, migrate with the new image, then switch
docker compose --env-file ../.env build api
docker compose --env-file ../.env run --rm api alembic upgrade head
docker compose --env-file ../.env run --rm api alembic current       # expect 0030 (head)
docker compose --env-file ../.env up -d api
sleep 10 && curl -fsS https://api.cinematiccelebration.in/healthz
```

The migration only adds tables and columns with defaults; server events stay off
until switched on in admin. Rollback: `git checkout <previous commit>`, rebuild,
`up -d api` (no downgrade needed). `alembic downgrade 0029` drops the Meta tables.

### `META_CAPI_ACCESS_TOKEN`

- **Set:** add `META_CAPI_ACCESS_TOKEN=<token>` to `~/Cinematic-Celebration-Apps/.env`
  (edit with `nano`, never `echo` it into the shell history), then:

  ```bash
  cd ~/Cinematic-Celebration-Apps/deploy
  docker compose --env-file ../.env up -d --force-recreate api
  grep -c '^META_CAPI_ACCESS_TOKEN=.' ../.env    # 1 = set (prints no value)
  ```

  Admin **Meta Ads** then shows "Access token: set on the server". Press **Test
  connection**.
- **Rotate:** generate a new token in Events Manager, replace the value, recreate
  the API as above, press **Test connection**.
- **Remove:** delete the line, recreate the API. Nothing more is sent and the server
  switch cannot be turned on. Waiting events stay queued; any older than about 7
  days are marked failed (`too_old`) and never sent.

Optional settings (defaults are fine): `META_GRAPH_API_VERSION` (`v27.0`),
`META_BATCH_SIZE` (20), `META_MAX_ATTEMPTS` (8), `META_REQUEST_TIMEOUT_SECONDS` (10).

### Cron line

Add next to the `expire_pending` line (`crontab -e`; copy that line's path and log
folder exactly, only the job name and log file change):

```cron
* * * * * cd /home/deploy/Cinematic-Celebration-Apps/deploy && /usr/bin/docker compose --env-file ../.env exec -T api python -m app.jobs.deliver_meta_events >> /var/log/cc/meta.log 2>&1
```

It exits at once while server events are off. Run it by hand:

```bash
cd ~/Cinematic-Celebration-Apps/deploy && docker compose --env-file ../.env exec -T api python -m app.jobs.deliver_meta_events
```

### When something looks wrong

- `tail -n 20 /var/log/cc/meta.log`: each run logs `meta_delivery_completed` with
  `skipped_reason` (`server_events_off`, `no_token`) or the counts sent, retrying and
  failed. Each attempt logs `meta_event_attempt` with the event name, id, status and
  HTTP status. No token, IP, phone or email is ever logged.
- Everything failing with HTTP 400/401/403: the token is wrong, expired or for
  another dataset. Rotate it.
- Waiting keeps growing: check the cron line is installed (`crontab -l`) and that
  the log shows runs every minute.
- Quick counts (read-only):

  ```bash
  docker compose --env-file ../.env exec -T postgres psql -U cinematic -d cinematic -c "select event_name, status, count(*) from meta_events where created_at > now() - interval '7 days' group by 1, 2 order by 1, 2;"
  ```

- Events per day and status, all time (read-only). Use this to check the count on
  the Meta Ads page:

  ```bash
  docker compose --env-file ../.env exec -T postgres psql -U cinematic -d cinematic -c "select date(created_at at time zone 'Asia/Kolkata') as day, status, count(*) from meta_events group by 1, 2 order by 1, 2;"
  ```

  The **Server events: last 7 days** panel on the Meta Ads page is a rolling window:
  it counts events queued in the last 7 days, measured from the moment you open the
  page. So the number falls as older events age out (it is not a running total).
  Every event stays in the table; only the stored payload is cleared, after 90 days.
  The days inside the last 7 days should add up to what the page shows; any `failed`
  or `pending` rows that stay for more than a few minutes need the checks above.

---

## 11. Past bookings access for staff and receptionists

Admins always see every date in the Bookings page. Staff and receptionists see only
today (IST) and later, unless an admin ticks **Past bookings** for them in
**Staff & Users**. The API enforces it on the Bookings list and search (including
text search and every date filter), and a change applies on the user's next request,
with no new login.

**Deploy (migration `0031`, adds `users.can_view_past_bookings`, default false):**

```bash
cd ~/Cinematic-Celebration-Apps && git pull --ff-only && cd deploy
docker compose --env-file ../.env exec -T postgres pg_dump -U cinematic -d cinematic -Fc > ~/pre_0031_$(date +%F).dump
ls -lh ~/pre_0031_*.dump             # must be a real size, not 0
docker compose --env-file ../.env build api
docker compose --env-file ../.env run --rm api alembic upgrade head
docker compose --env-file ../.env run --rm api alembic current       # expect 0031 (head)
docker compose --env-file ../.env up -d api
sleep 10 && curl -fsS https://api.cinematiccelebration.in/healthz
```

**Every existing staff and receptionist account starts with the box off**, so they
lose sight of yesterday and earlier as soon as the API is switched. Tick the box in
**Staff & Users** for anyone who needs past bookings (for example whoever records
balance payments the day after). Rollback: `git checkout <previous commit>`, rebuild,
`up -d api`; the column is harmless to the old code.

**Not covered:** only the Bookings list and search are limited. The timesheet, cake
sheet and a booking opened directly by its link are unchanged.

**Grace after a booking closes (4 hours).** Without past-booking access, a booking also
stays in the list until 4 hours after it closes, so an overnight booking (for example
11 PM to 1 AM, dated the day it starts) is still there after midnight. The closing time
is the booking's date + start time + length + any extra time, so a booking that runs
past midnight closes on the next day. The 4 hours is `PAST_BOOKING_GRACE_HOURS` in
`apps/api/app/services/booking.py` and `PAST_GRACE_HOURS` in
`apps/admin/src/features/bookings/past-dates.ts`; change both together. In the first
hours after midnight the Bookings page starts on yesterday through today, and the date
inputs allow yesterday, for these users. This is a code-only change: redeploy the API
(no migration, no backup needed beyond your usual habit).

---

## Notes

- Always include `--env-file ../.env`.
- `psql` heredocs and the Python heredoc in section 1 must keep their real line
  breaks — do not paste them as a single collapsed line.
- Rotate any payment gateway keys that were ever shared in chat or a file.
- Rotate all secrets (DB password, JWT secret, R2 keys, owner password) before
  production cutover; the staging values were shared in plaintext during setup.
