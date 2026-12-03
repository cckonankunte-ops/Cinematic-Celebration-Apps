/**
 * Remembers the booking a customer is paying for, so the booking page can offer
 * "Resume payment" if they come back (for example with the browser Back button
 * from the payment page). Only a booking token is stored, never personal data.
 */

const KEY = 'cc_pending_booking';

export function rememberPendingBooking(token: string): void {
  try {
    window.localStorage.setItem(KEY, token);
  } catch {
    // Storage can be blocked (private mode); resuming is then just unavailable.
  }
}

export function readPendingBooking(): string | null {
  try {
    return window.localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function forgetPendingBooking(): void {
  try {
    window.localStorage.removeItem(KEY);
  } catch {
    // Nothing to clear.
  }
}
