# Meta ads tracking

The site and the API tell Meta what visitors do, so Meta can build audiences and your
ads can optimise for leads and bookings instead of just clicks.

- **Part 1, browser pixel:** the Meta Pixel on the customer site.
- **Part 2, server events (Conversions API):** the API also sends Lead and Purchase
  to Meta directly, so they still count when an ad blocker or iPhone privacy setting
  stops the pixel, or when a customer pays and never comes back to the page.

Both send the same event ids, so Meta keeps one of each pair ("deduplication").

## What is sent, and when

| Event | When | Browser sends | Server sends |
|---|---|---|---|
| PageView | Every page load | Nothing extra | Not sent |
| ViewContent | A plan is opened on the booking page (once per plan per page) | Plan name | Not sent |
| Lead | Valid phone at step 1, a saved enquiry (home or contact page), or a booking request. One per person | Plan name when known | Same event, with hashed phone and email |
| Purchase | The first verified payment of a website booking | Amount paid, plan name (only in the browser that paid) | Same event, amount of that first payment |

Ids:

- Lead: `lead-<32 hex>`, made by the API once per lead and returned to the browser as
  `lead_event_id` (step 1, enquiry and booking answers). A booking with no lead uses
  `lead-<booking token>`.
- Purchase: `purchase-<booking token>`. One per booking. Later payments, voids and
  replacements send nothing more.

Never sent: name, booking number. The browser never sends phone or email. The server
sends phone (as `91` + 10 digits) and email only SHA-256 hashed, plus the IP address,
browser (user agent), the `_fbp` / `_fbc` cookies and the page address without its
query string. A bot that fills the hidden form field gets no Lead id, so nothing is
sent for it.

Only website bookings send a Purchase (bookings staff create in admin never do). A
booking counts as a website booking when it was made while server events were on.
Nothing is sent later for things that happened while server events were off.

## Part 1: turn on the pixel

1. In Meta Events Manager choose **Connect data sources**, then **Web**, then **Meta
   Pixel**. Name it, and copy the Pixel ID (a long number). The dataset ID is the
   same number.
2. In admin, open **Meta Ads** (admins only). Paste the Pixel ID, tick **Turn tracking
   on** and **Save**. Visitors get it within about a minute.
3. Check it with the Chrome extension *Meta Pixel Helper*: it should show PageView.
4. Verify the domain `cinematiccelebration.in` in Meta Business Settings (**Brand
   safety**, then **Domains**).
5. Create the ad with a **Leads** or **Sales** goal, website as the conversion location,
   and **Lead** (more volume) or **Purchase** (higher quality) as the conversion event.

Leave **Automatic Advanced Matching** off in Meta: the server already sends hashed
contact details.

## Part 2: turn on server events

### 1. Create the access token

In Events Manager, open the dataset (the pixel), then **Settings**, then **Conversions
API**, then **Generate access token**. Copy it once. It is a secret: never paste it in
chat, email, git or the admin panel.

### 2. Put it on the server

On the droplet, add one line to `~/Cinematic-Celebration-Apps/.env`:

```
META_CAPI_ACCESS_TOKEN=<the token>
```

Then recreate the API so it reads the file (runbook section 10). In admin, **Meta Ads**
should now say "Access token: set on the server". The token is never shown anywhere,
only whether it is set.

### 3. Test with a Test Event Code

1. In Events Manager open **Test events** and copy the **Test Event Code** (for
   example `TEST12345`).
2. In admin, **Meta Ads**: paste it into **Test Event Code** and **Save**.
3. Press **Test connection**. "Connected to <dataset name>." means the token works.
   A permission error can mean the token cannot read the dataset even though it can
   send events; the first test event below is the real proof.
4. Tick **Send server events** and **Save**.
5. On the customer site make a test enquiry (and, if you like, a small test payment).
   Within a minute or two **Test events** should show Lead (and Purchase) from both
   **Browser** and **Server**, marked as deduplicated.
6. **Clear the Test Event Code and Save.** While it is set, server events go to Test
   events only and do not count for your ads.

### 4. Watch it

**Meta Ads** shows the last 7 days: Sent, Waiting and Failed. Waiting events go out
within a minute; if Meta is busy they retry (1 minute, doubling, at most 6 hours, 8
tries). In Events Manager, **Overview** shows browser and server counts per event and
the deduplication rate; allow a day or two for numbers to settle.

Failed means Meta refused the event (for example a wrong or expired token) or it was
too close to Meta's 7-day limit. Fix the cause; new events then send normally.

### Rotate the token

Create a new token in Events Manager, replace the value in `.env`, recreate the API,
press **Test connection**. Then remove the old token in Events Manager if it offers
that. Events waiting during the swap are sent with the new token.

### Turn server events off

Untick **Send server events** and **Save**: nothing more is sent, and nothing that
happens while off is sent later. Turning **tracking** off also turns server events off.
To remove the token completely, delete the line from `.env` and recreate the API; the
switch then cannot be turned on.

## How it works

- `meta_settings` (one row): tracking on/off, Pixel ID, server switch, Test Event
  Code. No secrets. Migrations `0029` and `0030`.
- `meta_events` is an outbox. A row is written in the same transaction as the
  enquiry, booking or payment, and the unique `(event_name, event_id)` means a repeat
  webhook, status check or retry can never queue a second one. Tracking errors never
  break a booking, enquiry or payment.
- `meta_contexts` keeps the cookies, IP and browser for a lead or a website booking.
  IP and browser are cleared after 30 days; stored payloads of sent or failed events
  after 90 days.
- `python -m app.jobs.deliver_meta_events` runs every minute from cron. It sends each
  event on its own, with no database transaction open during the call, and is safe
  to run twice at once (`FOR UPDATE SKIP LOCKED`).
- The visitor IP is what Caddy sees (`api.` is DNS only, not proxied by Cloudflare).
  If the `api` DNS record is ever switched to proxied (orange cloud), revisit this.
- Graph API `v27.0` (`META_GRAPH_API_VERSION`). Requests go only to
  `graph.facebook.com`, with no redirects and a 10 second timeout.

Admin API (admin only): `GET/PATCH /api/v1/admin/meta-tracking/settings`,
`POST /api/v1/admin/meta-tracking/test-connection`,
`GET /api/v1/admin/meta-tracking/summary`. Public: `GET
/api/v1/public/meta-tracking/config` (`enabled`, `pixel_id` only).

## Privacy

The privacy policy section "Advertising and measurement" says what the pixel and the
server send, including hashed phone and email. There is no cookie consent banner. Add
one if you want to follow stricter rules for visitors from other countries.
