import { describe, expect, it } from 'vitest';

import { bookingCreateSchema } from './booking-schema';
import { REMOVE_ADDON, idFromSelect, withRemovedAddons } from './booking-clear';

const withCake = {
  occasion_id: null,
  items: [
    { kind: 'cake', item_id: 5 },
    { kind: 'decor', item_id: 9 },
  ],
};
const withOccasion = { occasion_id: 3, items: [] };
const withNeither = { occasion_id: null, items: [{ kind: 'decor', item_id: 9 }] };

describe('withRemovedAddons', () => {
  it('sends 0 to remove a cake the booking had when the form has none', () => {
    expect(withRemovedAddons({ people: 2 }, withCake)).toEqual({
      people: 2,
      cake_id: REMOVE_ADDON,
    });
  });

  it('sends 0 to remove an occasion the booking had when the form has none', () => {
    expect(withRemovedAddons({ people: 2 }, withOccasion)).toEqual({
      people: 2,
      occasion_id: REMOVE_ADDON,
    });
  });

  it('removes both at once', () => {
    const both = { occasion_id: 3, items: [{ kind: 'cake', item_id: 5 }] };
    expect(withRemovedAddons({}, both)).toEqual({ cake_id: 0, occasion_id: 0 });
  });

  it('keeps the form value when a cake or occasion is still chosen', () => {
    const both = { occasion_id: 3, items: [{ kind: 'cake', item_id: 5 }] };
    expect(withRemovedAddons({ cake_id: 8, occasion_id: 4 }, both)).toEqual({
      cake_id: 8,
      occasion_id: 4,
    });
  });

  it('adds nothing when the booking had neither', () => {
    expect(withRemovedAddons({ people: 2 }, withNeither)).toEqual({ people: 2 });
  });

  it('ignores a cake line with no catalog item behind it', () => {
    const orphan = { occasion_id: null, items: [{ kind: 'cake', item_id: null }] };
    expect(withRemovedAddons({}, orphan)).toEqual({});
  });

  it('does not change the object it is given', () => {
    const body = { people: 2 };
    withRemovedAddons(body, withCake);
    expect(body).toEqual({ people: 2 });
  });
});

describe('idFromSelect', () => {
  it('gives the id as a number for a chosen option', () => {
    expect(idFromSelect('12')).toBe(12);
  });

  it('gives an empty string, never undefined, for "None"', () => {
    // undefined would make the form show the field's original default again.
    expect(idFromSelect('')).toBe('');
  });

  it('is still read as "no cake" and "no occasion" when the form is saved', () => {
    const parsed = bookingCreateSchema.parse({
      location_id: 1,
      plan_id: 3,
      slot_id: 7,
      booking_date: '2025-12-25',
      booking_name: 'Priya S',
      phone: '9876543210',
      people: 4,
      cake_id: idFromSelect(''),
      occasion_id: idFromSelect(''),
    });
    expect(parsed.cake_id).toBeUndefined();
    expect(parsed.occasion_id).toBeUndefined();
  });

  it('keeps a chosen cake and occasion when the form is saved', () => {
    const parsed = bookingCreateSchema.parse({
      location_id: 1,
      plan_id: 3,
      slot_id: 7,
      booking_date: '2025-12-25',
      booking_name: 'Priya S',
      phone: '9876543210',
      people: 4,
      cake_id: idFromSelect('5'),
      occasion_id: idFromSelect('2'),
    });
    expect(parsed.cake_id).toBe(5);
    expect(parsed.occasion_id).toBe(2);
  });
});
