/**
 * Date limit on the Bookings page for people who may not see past bookings.
 *
 * Admins, and staff or receptionists an admin ticked "can view past bookings" for,
 * can pick any date. Everyone else sees today and later, plus any booking that closed
 * less than `PAST_GRACE_HOURS` ago, so an overnight booking (say 11 PM to 1 AM, dated
 * the day it starts) is still listed after midnight. The server enforces this on every
 * list request; this only keeps the screen from offering dates the server will not
 * return, so a date picked or restored from this tab's last visit is moved up to the
 * earliest date that can still hold a visible booking.
 */

import { istDateOf } from '@/lib/dates';

/** Hours a booking stays listed after it closes. Mirrors `PAST_BOOKING_GRACE_HOURS` in the API. */
export const PAST_GRACE_HOURS = 4;

/**
 * The earliest booking date (`YYYY-MM-DD`, IST) that can still hold a visible booking:
 * the date of "now minus the grace". After 04:00 IST it is today; between midnight and
 * 04:00 it is yesterday.
 */
export function earliestVisibleDate(now: Date = new Date()): string {
  return istDateOf(new Date(now.getTime() - PAST_GRACE_HOURS * 60 * 60 * 1000));
}

/** A date filter value (`YYYY-MM-DD`, or `''` for none) held to `earliest` or later. */
export function limitToEarliest(value: string, earliest: string): string {
  // ISO dates compare correctly as plain strings.
  return value !== '' && value < earliest ? earliest : value;
}
