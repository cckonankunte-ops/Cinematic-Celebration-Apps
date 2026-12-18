/**
 * Date limit on the Bookings page for people who may not see past bookings.
 *
 * Admins, and staff or receptionists an admin ticked "can view past bookings" for,
 * can pick any date. Everyone else is held to today and later. The server enforces
 * this on every list request; this only keeps the screen from offering what the
 * server will not return, so a past date picked or restored from this tab's last
 * visit becomes today instead of an empty list.
 */

/** A date filter value (`YYYY-MM-DD`, or `''` for none) held to `today` or later. */
export function limitToToday(value: string, today: string): string {
  // ISO dates compare correctly as plain strings.
  return value !== '' && value < today ? today : value;
}
