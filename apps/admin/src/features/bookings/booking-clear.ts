/**
 * Removing a cake or an occasion when editing a booking.
 *
 * The edit API treats a missing `cake_id` / `occasion_id` as "keep what is there", so
 * choosing "None" in the form (which leaves the field empty) would change nothing.
 * To remove one, the API wants the explicit value 0. This sends 0 only when the
 * booking has one and the form no longer does, so every other edit is unchanged.
 */

/** The API value that means "remove" for `cake_id` and `occasion_id` on edit. */
export const REMOVE_ADDON = 0;

interface ClearableBody {
  cake_id?: number;
  occasion_id?: number;
}

interface ExistingBooking {
  occasion_id: number | null;
  items: ReadonlyArray<{ kind: string; item_id: number | null }>;
}

export function withRemovedAddons<T extends object>(
  body: T,
  booking: ExistingBooking,
): T & ClearableBody {
  const hadCake = booking.items.some((it) => it.kind === 'cake' && it.item_id !== null);
  const hadOccasion = booking.occasion_id !== null;
  // A copy, so the caller's object is never changed.
  const next = { ...body } as T & ClearableBody;
  if (hadCake && next.cake_id === undefined) {
    next.cake_id = REMOVE_ADDON;
  }
  if (hadOccasion && next.occasion_id === undefined) {
    next.occasion_id = REMOVE_ADDON;
  }
  return next;
}
