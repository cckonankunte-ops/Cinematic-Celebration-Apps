import { describe, expect, it } from 'vitest';

import { REMOVE_ADDON, withRemovedAddons } from './booking-clear';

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
