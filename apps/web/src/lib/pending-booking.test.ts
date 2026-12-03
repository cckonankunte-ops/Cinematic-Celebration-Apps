import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  forgetPendingBooking,
  readPendingBooking,
  rememberPendingBooking,
  takePurchaseMarker,
} from './pending-booking';

describe('pending booking memory', () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => vi.useRealTimers());

  it('remembers and forgets the booking being paid', () => {
    rememberPendingBooking('tok');
    expect(readPendingBooking()).toBe('tok');
    forgetPendingBooking();
    expect(readPendingBooking()).toBeNull();
  });

  it('lets the paying browser claim the Purchase marker once', () => {
    rememberPendingBooking('tok');

    expect(takePurchaseMarker('tok')).toBe(true);
    expect(takePurchaseMarker('tok')).toBe(false);
  });

  it('keeps the marker when the booking is forgotten', () => {
    rememberPendingBooking('tok');
    forgetPendingBooking();

    expect(takePurchaseMarker('tok')).toBe(true);
  });

  it('refuses a marker for another booking, and keeps it for the right one', () => {
    rememberPendingBooking('tok');

    expect(takePurchaseMarker('someone-else')).toBe(false);
    expect(takePurchaseMarker('tok')).toBe(true);
  });

  it('refuses a marker nobody set', () => {
    expect(takePurchaseMarker('tok')).toBe(false);
  });

  it('refuses a marker that is hours old', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-01T10:00:00Z'));
    rememberPendingBooking('tok');
    vi.setSystemTime(new Date('2026-12-01T14:00:00Z'));

    expect(takePurchaseMarker('tok')).toBe(false);
  });

  it('ignores a damaged marker', () => {
    window.localStorage.setItem('cc_awaiting_purchase', '{not json');
    expect(takePurchaseMarker('tok')).toBe(false);
  });
});
