# Payment channels and Payment history

Every payment in the ledger has a **method** (how the customer paid) and a
**channel** (where the money was received). Staff pick the channel when they
record a payment; it is how you reconcile each source separately.

## Channels

| Channel | Meaning |
|---|---|
| Cash | physical cash at the venue |
| Shop QR | UPI scanned at the counter (the physical merchant QR). **Preselected.** |
| POS machine | card swipe on the POS terminal |
| Advance QR | the manual UPI advance paid to our UPI ID before arrival |
| Cashfree online | UPI or card paid on the website (set by the system only) |
| Other | anything else |

Older payments, recorded before channels existed, show **Not specified**. Their
cash payments were backfilled as Cash.

## Recording a payment

- **Record payment** (on a booking) and **Advance paid now** (when creating a
  booking) both have a **Received via** field, defaulting to Shop QR.
- Choosing a channel presets the method (Shop QR to UPI, POS machine to card,
  Cash to cash, Advance QR to UPI). You can still change the method, for example
  UPI on the POS machine.
- One rule: the **cash method and the Cash channel go together**. The form and
  the API both refuse any other pairing for cash.
- A voided payment's reversing entry keeps the original channel, so a void nets
  to zero inside its channel.

## Payment history (Analytics, admin only)

Analytics has a fourth tab, **Payment history**.

- **Filters:** branch, From and To date (both default to today), and channel
  chips (none selected means all channels, including Not specified).
- **Rows:** one per payment, oldest first, with the date and time recorded (IST),
  booking reference (opens the booking), customer, channel, method, amount,
  who recorded it, and the reference or note.
- **Voids:** a voided payment is labelled **Voided**, and its reversing entry
  appears as its own negative row labelled **Reversal**, on the day it was made.
  The list always adds up to the ledger.
- **Cards:** Total received (net), the number of payments, and a total per
  channel, covering the whole date range even if only the first 200 rows are
  loaded. Use **Load more** to see the rest.
- **Export:** the Export button gives an Excel file with the same rows and
  totals. Very large ranges (over 20,000 payments) ask you to narrow the range.

The Today income, Slot amount and Bookings created tabs are unchanged.
