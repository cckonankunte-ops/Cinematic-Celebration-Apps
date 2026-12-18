import { describe, expect, it } from 'vitest';

import { limitToToday } from './past-dates';

const TODAY = '2026-12-10';

describe('limitToToday', () => {
  it('moves a past date to today', () => {
    expect(limitToToday('2026-12-09', TODAY)).toBe(TODAY);
    expect(limitToToday('2025-01-01', TODAY)).toBe(TODAY);
  });

  it('keeps today and later dates', () => {
    expect(limitToToday(TODAY, TODAY)).toBe(TODAY);
    expect(limitToToday('2026-12-11', TODAY)).toBe('2026-12-11');
    expect(limitToToday('2027-01-01', TODAY)).toBe('2027-01-01');
  });

  it('leaves an empty filter empty', () => {
    expect(limitToToday('', TODAY)).toBe('');
  });

  it('compares across month and year boundaries', () => {
    expect(limitToToday('2026-11-30', '2026-12-01')).toBe('2026-12-01');
    expect(limitToToday('2026-12-31', '2027-01-01')).toBe('2027-01-01');
  });
});
