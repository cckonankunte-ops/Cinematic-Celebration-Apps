/**
 * Pure helpers for the online-payment parts of the booking-status page.
 * Kept free of React so they are easy to test.
 */

import type { BookingStatus, CancelOutcome } from './api';

export type PaymentBanner =
  | 'none' // manual booking: no online state to show
  | 'confirmed' // paid and accepted
  | 'processing' // payment in flight or just returned: keep checking
  | 'awaiting' // not paid yet, hold running: offer "Pay now"
  | 'failed' // last attempt failed, hold running: offer "Try again"
  | 'released' // the customer gave the slot up
  | 'ended'; // hold over without payment

/** `mm:ss` left until the hold ends (never negative). */
export function formatCountdown(msLeft: number): string {
  const total = Math.max(0, Math.floor(msLeft / 1000));
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

/** Milliseconds until the hold ends, or 0 when there is none. */
export function holdMsLeft(status: BookingStatus, now: number): number {
  if (!status.hold_expires_at) {
    return 0;
  }
  return Math.max(0, new Date(status.hold_expires_at).getTime() - now);
}

/** Which message and buttons the page should show for this booking. */
export function paymentBanner(status: BookingStatus, now: number): PaymentBanner {
  if (status.payment_mode !== 'gateway') {
    return 'none';
  }
  if (status.payment_state === 'paid' || status.status === 'accepted') {
    return 'confirmed';
  }
  if (status.status === 'cancelled') {
    return 'released';
  }
  if (status.status !== 'pending') {
    return 'ended';
  }
  const holding = holdMsLeft(status, now) > 0;
  if (!holding) {
    // A payment started before the hold ended may still land (grace period).
    return status.payment_in_progress && shouldPoll(status, now) ? 'processing' : 'ended';
  }
  // "Confirming" only when the gateway really has a payment under way. Merely
  // having opened the payment page (and gone Back) is still "awaiting".
  if (status.payment_in_progress) {
    return 'processing';
  }
  if (status.payment_state === 'failed') {
    return 'failed';
  }
  return 'awaiting';
}

/** True when giving the booking up freed its slot. */
export function wasReleased(outcome: CancelOutcome): boolean {
  return outcome === 'released' || outcome === 'already_released';
}

/** Plain-language reason a hold could not be given up (null when it was). */
export function cancelRefusal(outcome: CancelOutcome): string | null {
  switch (outcome) {
    case 'released':
    case 'already_released':
      return null;
    case 'in_progress':
      return (
        'A payment is being processed for this booking, so it cannot be cancelled ' +
        'right now. Please wait a minute and check again.'
      );
    case 'paid':
      return 'This booking has already been paid and is confirmed.';
    case 'money_recorded':
      return (
        'Some money has already been received for this booking, so it cannot be ' +
        'cancelled here. Please contact us.'
      );
    default:
      return 'This booking cannot be cancelled here. Please contact us.';
  }
}

/** Matches the server's GATEWAY_GRACE_MINUTES default. */
const GRACE_MS = 10 * 60 * 1000;

/** Keep polling while a pending online booking can still change. */
export function shouldPoll(status: BookingStatus, now: number): boolean {
  if (
    status.payment_mode !== 'gateway' ||
    status.status !== 'pending' ||
    !status.hold_expires_at
  ) {
    return false;
  }
  return now < new Date(status.hold_expires_at).getTime() + GRACE_MS;
}
