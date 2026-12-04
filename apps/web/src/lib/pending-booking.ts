/**
 * Remembers the booking a customer is paying for, so the booking page can offer
 * "Resume payment" if they come back (for example with the browser Back button
 * from the payment page). Only a booking token is stored, never personal data.
 */

const KEY = 'cc_pending_booking';
const PURCHASE_KEY = 'cc_awaiting_purchase';
const PURCHASE_WINDOW_MS = 3 * 60 * 60 * 1000;

export function rememberPendingBooking(token: string): void {
  try {
    window.localStorage.setItem(KEY, token);
    // This browser is about to pay, so it may report the Purchase when it returns.
    window.localStorage.setItem(
      PURCHASE_KEY,
      JSON.stringify({ token, at: Date.now() }),
    );
  } catch {
    // Storage can be blocked (private mode); resuming is then just unavailable.
  }
}

/**
 * True once, for a booking this browser started paying for in the last few hours.
 * Used so the Purchase event is reported by the browser that paid, once, and not
 * by anyone who later opens the booking link.
 */
export function takePurchaseMarker(token: string): boolean {
  try {
    const raw = window.localStorage.getItem(PURCHASE_KEY);
    if (!raw) {
      return false;
    }
    const marker = JSON.parse(raw) as { token?: unknown; at?: unknown };
    if (marker.token !== token || typeof marker.at !== 'number') {
      return false;
    }
    window.localStorage.removeItem(PURCHASE_KEY);
    return Date.now() - marker.at < PURCHASE_WINDOW_MS;
  } catch {
    return false;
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
