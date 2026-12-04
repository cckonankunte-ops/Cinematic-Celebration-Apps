# Meta ads tracking (part 1: browser pixel)

The customer site tells Meta what visitors do, so Meta can build audiences and your
ads can optimise for leads and bookings instead of just clicks. Part 1 uses the Meta
Pixel in the browser only. Server-side events (Conversions API), an event log and
retries are a later part.

## What is sent, and when

| Event | When it fires | Sent to Meta |
|---|---|---|
| PageView | Every page load | Nothing extra |
| ViewContent | A visitor opens a plan in the booking page (once per plan per page) | Plan name |
| Lead | A valid phone is saved at step 1 of the booking page, an enquiry form (home page or contact page) is saved, or a booking request is submitted. One Lead per person: the booking request reuses the step 1 id | Plan name when known |
| Purchase | The online advance is paid and the booking page shows "Payment received", in the browser that paid | Amount paid (INR) and plan name |

Never sent from the browser: name, phone number, email address, booking number. A
bot that fills the hidden form field is not counted as a Lead.

Each event carries an id so Meta can ignore a duplicate. Lead ids are
`lead-<lead token or booking token>` and `lead-enquiry-<random>`; Purchase is
`purchase-<booking token>`. Each is sent once per browser.

## Turn it on

1. In Meta Events Manager choose **Connect data sources**, then **Web**, then **Meta
   Pixel**. Name it, and copy the Pixel ID (a long number).
2. In the admin panel, open **Meta Ads** (admins only). Paste the Pixel ID, tick **Turn
   tracking on** and **Save**. Tracking reaches visitors within about a minute.
3. Check it: install the Chrome extension *Meta Pixel Helper* and open the site. It
   should show PageView for your pixel. In Events Manager, open **Test events**, enter
   the site address, and make a test enquiry to see Lead arrive.
4. Verify the domain `cinematiccelebration.in` in Meta Business Settings
   (**Brand safety**, then **Domains**), and pick the events to prioritise for
   iPhone traffic in **Events Manager**, **Aggregated Event Measurement**.
5. Create the ad with a **Leads** or **Sales** goal, website as the conversion
   location, and choose **Lead** (more volume) or **Purchase** (higher quality) as the
   conversion event. Meta needs a steady flow of events to learn, so start with Lead.

To turn it off, untick the switch and save. Nothing is sent after the page refreshes
its settings (about a minute). The saved Pixel ID is kept.

## How it works

- `meta_settings` (one row): on or off, and the Pixel ID. Migration `0029`. Nothing
  secret is stored. No row means off.
- `GET /api/v1/public/meta-tracking/config` returns only `enabled` and `pixel_id`,
  cached up to 60 seconds. `GET/PATCH /api/v1/admin/meta-tracking/settings` are
  admin-only.
- The site (`apps/web/src/lib/tracking/`) asks for that config on each page load. If
  it is off, slow (over 3 seconds) or fails, no Meta script loads and the page works
  as normal. A blocked Meta script changes nothing for the booking flow.
- The Purchase is reported only by the browser that started the payment (a marker is
  kept for 3 hours) and only once, so opening an old booking link later does nothing.

## Known limits (what a later part adds)

- Ad blockers, strict iPhone privacy settings and closing the tab early lose some
  events. Server-side events fix this.
- A payment accepted when the customer never returns to the page, a cash payment, or
  a booking staff accept later is not reported as a Purchase.
- Ad source for each booking is already saved with the lead (utm and fbclid, in the
  lead dashboard). The Meta cookies `_fbp` and `_fbc` are not stored yet.
- Meta can take a day or two to show events in reports. Treat the first week as a
  warm-up.

## Privacy

The privacy policy has an "Advertising and measurement" section. There is no cookie
consent banner. Add one if you want to follow stricter rules for visitors from other
countries.
