import { describe, expect, it } from 'vitest';

import { PAST_GRACE_HOURS, earliestVisibleDate, limitToEarliest } from './past-dates';

const TODAY = '2026-12-10';

describe('limitToEarliest', () => {
  it('moves an earlier date up to the earliest allowed one', () => {
    expect(limitToEarliest('2026-12-09', TODAY)).toBe(TODAY);
    expect(limitToEarliest('2025-01-01', TODAY)).toBe(TODAY);
  });

  it('keeps the earliest date and later ones', () => {
    expect(limitToEarliest(TODAY, TODAY)).toBe(TODAY);
    expect(limitToEarliest('2026-12-11', TODAY)).toBe('2026-12-11');
    expect(limitToEarliest('2027-01-01', TODAY)).toBe('2027-01-01');
  });

  it('leaves an empty filter empty', () => {
    expect(limitToEarliest('', TODAY)).toBe('');
  });

  it('compares across month and year boundaries', () => {
    expect(limitToEarliest('2026-11-30', '2026-12-01')).toBe('2026-12-01');
    expect(limitToEarliest('2026-12-31', '2027-01-01')).toBe('2027-01-01');
  });

  it('lets yesterday through when the earliest date is yesterday', () => {
    expect(limitToEarliest('2026-12-17', '2026-12-17')).toBe('2026-12-17');
    expect(limitToEarliest('2026-12-16', '2026-12-17')).toBe('2026-12-17');
  });
});

describe('earliestVisibleDate', () => {
  // IST is UTC+5:30, so 18:59Z on the 17th is 00:29 IST on the 18th.
  it('is yesterday just after midnight IST', () => {
    expect(earliestVisibleDate(new Date('2026-12-17T18:59:00Z'))).toBe('2026-12-17');
  });

  it('is still yesterday at 03:59 IST', () => {
    expect(earliestVisibleDate(new Date('2026-12-17T22:29:00Z'))).toBe('2026-12-17');
  });

  it('becomes today at 04:00 IST', () => {
    expect(earliestVisibleDate(new Date('2026-12-17T22:30:00Z'))).toBe('2026-12-18');
  });

  it('is today during the day and late at night', () => {
    expect(earliestVisibleDate(new Date('2026-12-18T06:30:00Z'))).toBe('2026-12-18'); // noon IST
    expect(earliestVisibleDate(new Date('2026-12-18T18:00:00Z'))).toBe('2026-12-18'); // 23:30 IST
  });

  it('follows the IST date, not the UTC date, across a month end', () => {
    // 02:00 IST on 1 Jan is 20:30Z on 31 Dec: the grace reaches back to 31 Dec.
    expect(earliestVisibleDate(new Date('2026-12-31T20:30:00Z'))).toBe('2026-12-31');
  });

  it('matches the grace the API uses', () => {
    expect(PAST_GRACE_HOURS).toBe(4);
  });
});
