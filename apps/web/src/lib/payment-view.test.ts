import { describe, expect, it } from 'vitest';
import type { BookingStatus } from './api';
import {
  formatCountdown,
  holdMsLeft,
  paymentBanner,
  shouldPoll,
} from './payment-view';

const NOW = Date.parse('2026-12-01T10:00:00Z');
const minutes = (n: number): string => new Date(NOW + n * 60_000).toISOString();

function status(overrides: Partial<BookingStatus> = {}): BookingStatus {
  return {
    booking_reference: 'CC-HUL-20261225-AB12',
    status: 'pending',
    booking_name: 'Priya',
    plan_title: 'Plan',
    slot_description: 'Slot',
    booking_date: '2026-12-25',
    people: 2,
    kids: 0,
    total_paise: 400000,
    amount_paid_paise: 0,
    amount_due_paise: 400000,
    is_paid: false,
    payment_mode: 'gateway',
    payment_state: 'awaiting',
    advance_paise: 50000,
    hold_expires_at: minutes(10),
    can_retry: true,
    ...overrides,
  };
}

describe('formatCountdown', () => {
  it('formats minutes and seconds', () => {
    expect(formatCountdown(125_000)).toBe('02:05');
    expect(formatCountdown(0)).toBe('00:00');
  });
  it('never goes negative', () => {
    expect(formatCountdown(-5000)).toBe('00:00');
  });
});

describe('holdMsLeft', () => {
  it('counts down to the hold end', () => {
    expect(holdMsLeft(status(), NOW)).toBe(10 * 60_000);
  });
  it('is zero with no hold or after it ends', () => {
    expect(holdMsLeft(status({ hold_expires_at: null }), NOW)).toBe(0);
    expect(holdMsLeft(status({ hold_expires_at: minutes(-1) }), NOW)).toBe(0);
  });
});

describe('paymentBanner', () => {
  it('shows nothing for a manual booking', () => {
    expect(paymentBanner(status({ payment_mode: 'manual' }), NOW, false)).toBe('none');
  });
  it('offers payment while the hold runs', () => {
    expect(paymentBanner(status(), NOW, false)).toBe('awaiting');
  });
  it('shows processing after returning from checkout', () => {
    expect(paymentBanner(status(), NOW, true)).toBe('processing');
  });
  it('offers a retry after a failed attempt', () => {
    expect(paymentBanner(status({ payment_state: 'failed' }), NOW, true)).toBe('failed');
  });
  it('confirms a paid booking', () => {
    expect(
      paymentBanner(status({ status: 'accepted', payment_state: 'paid' }), NOW, true),
    ).toBe('confirmed');
  });
  it('ends once the hold is over and nobody is paying', () => {
    const over = status({ hold_expires_at: minutes(-1) });
    expect(paymentBanner(over, NOW, false)).toBe('ended');
  });
  it('keeps checking in the grace period after returning from checkout', () => {
    const over = status({ hold_expires_at: minutes(-1) });
    expect(paymentBanner(over, NOW, true)).toBe('processing');
  });
  it('ends after the grace period', () => {
    const over = status({ hold_expires_at: minutes(-30) });
    expect(paymentBanner(over, NOW, true)).toBe('ended');
  });
  it('ends for an expired booking', () => {
    expect(paymentBanner(status({ status: 'expired' }), NOW, false)).toBe('ended');
  });
});

describe('shouldPoll', () => {
  it('polls a pending online booking, including the grace period', () => {
    expect(shouldPoll(status(), NOW)).toBe(true);
    expect(shouldPoll(status({ hold_expires_at: minutes(-5) }), NOW)).toBe(true);
  });
  it('stops after the grace period, when settled, or for manual bookings', () => {
    expect(shouldPoll(status({ hold_expires_at: minutes(-30) }), NOW)).toBe(false);
    expect(shouldPoll(status({ status: 'accepted' }), NOW)).toBe(false);
    expect(shouldPoll(status({ payment_mode: 'manual' }), NOW)).toBe(false);
  });
});
