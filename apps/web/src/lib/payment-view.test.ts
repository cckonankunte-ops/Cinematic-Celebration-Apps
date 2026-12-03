import { describe, expect, it } from 'vitest';
import type { BookingStatus } from './api';
import {
  cancelRefusal,
  formatCountdown,
  holdMsLeft,
  paymentBanner,
  shouldPoll,
  wasReleased,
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
    payment_in_progress: false,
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
    expect(paymentBanner(status({ payment_mode: 'manual' }), NOW)).toBe('none');
  });
  it('offers payment while the hold runs', () => {
    expect(paymentBanner(status(), NOW)).toBe('awaiting');
  });
  it('shows processing only when a payment is really under way', () => {
    expect(paymentBanner(status({ payment_in_progress: true }), NOW)).toBe('processing');
  });
  it('offers a retry after a failed attempt', () => {
    expect(paymentBanner(status({ payment_state: 'failed' }), NOW)).toBe('failed');
  });
  it('confirms a paid booking', () => {
    expect(paymentBanner(status({ status: 'accepted', payment_state: 'paid' }), NOW)).toBe(
      'confirmed',
    );
  });
  it('ends once the hold is over and nothing is under way', () => {
    const over = status({ hold_expires_at: minutes(-1) });
    expect(paymentBanner(over, NOW)).toBe('ended');
  });
  it('keeps checking in the grace period when a payment is under way', () => {
    const over = status({ hold_expires_at: minutes(-1), payment_in_progress: true });
    expect(paymentBanner(over, NOW)).toBe('processing');
  });
  it('ends after the grace period', () => {
    const over = status({ hold_expires_at: minutes(-30), payment_in_progress: true });
    expect(paymentBanner(over, NOW)).toBe('ended');
  });
  it('ends for an expired booking', () => {
    expect(paymentBanner(status({ status: 'expired' }), NOW)).toBe('ended');
  });
  it('says released for a cancelled booking', () => {
    expect(paymentBanner(status({ status: 'cancelled', can_retry: false }), NOW)).toBe(
      'released',
    );
  });
});

describe('giving a hold up', () => {
  it('counts released and already released as freeing the slot', () => {
    expect(wasReleased('released')).toBe(true);
    expect(wasReleased('already_released')).toBe(true);
    expect(wasReleased('in_progress')).toBe(false);
    expect(wasReleased('paid')).toBe(false);
  });
  it('explains every refusal, and none when it worked', () => {
    expect(cancelRefusal('released')).toBeNull();
    expect(cancelRefusal('already_released')).toBeNull();
    expect(cancelRefusal('in_progress')).toMatch(/being processed/i);
    expect(cancelRefusal('paid')).toMatch(/already been paid/i);
    expect(cancelRefusal('money_recorded')).toMatch(/contact us/i);
    expect(cancelRefusal('not_online')).toMatch(/contact us/i);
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

