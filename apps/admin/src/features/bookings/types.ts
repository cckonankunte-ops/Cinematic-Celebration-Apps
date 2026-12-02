/**
 * Booking + payment read types mirroring the API response schemas. These are
 * hand-written here to keep the feature typed in the meantime.
 *
 * `npm run gen:api` regenerates `src/api/schema.ts` from the live OpenAPI
 * schema (the real source of truth) and should be run in the Codespace once the
 * API is up. These hand-written types mirror that generated schema until then.
 */

export type BookingStatus =
  | 'pending'
  | 'accepted'
  | 'rejected'
  | 'expired'
  | 'cancelled';

export type PaymentMethod = 'cash' | 'upi' | 'card' | 'other';

/** One add-on line item snapshot on a booking. Mirrors `BookingItemRead`. */
export interface BookingItem {
  kind: string;
  item_id: number | null;
  name_snapshot: string;
  price_paise: number;
  quantity: number;
  weight_half_kg: number | null;
}

/** Mirrors the API `BookingRead`. */
export interface BookingRead {
  id: number;
  booking_reference: string;
  public_token: string;
  location_id: number;
  plan_id: number;
  slot_id: number | null; // null for open-mode bookings
  start_time: string | null; // IST "HH:MM:SS" (window snapshot)
  duration_minutes: number | null;
  booking_date: string;
  status: BookingStatus;
  booking_name: string;
  email: string | null;
  phone: string | null;
  special_person_name: string | null;
  name_on_cake: string | null;
  message: string | null;
  people: number;
  /** Kids (3-10 yrs); adults are `people`. */
  kids: number;
  occasion_id: number | null;
  plan_price_paise: number;
  extra_guest_paise: number;
  subtotal_paise: number;
  discount_paise: number;
  food_paise: number;
  other_paise: number;
  cleaning_paise: number;
  /** Admin-added extra time (open mode); 0 when none. */
  extra_minutes?: number;
  extra_time_price_paise?: number;
  led_name: string | null;
  coupon_code: string | null;
  coupon_discount_paise: number;
  total_paise: number;
  advance_paise: number;
  amount_paid_paise: number;
  amount_due_paise: number;
  is_paid: boolean;
  /** 'manual' (staff confirm the money) or 'gateway' (paid online). */
  payment_mode?: 'manual' | 'gateway';
  /** Online money sits on a booking that should not keep it: refund, then void. */
  needs_refund?: boolean;
  items: BookingItem[];
  payments: PaymentRead[];
  created_at: string;
}

/**
 * Mirrors the API `BookingListItem`. The payment-derived fields may be absent
 * on some deployments, so they are optional and handled defensively in the UI.
 */
export interface BookingListItem {
  id: number;
  booking_reference: string;
  booking_date: string;
  slot_id?: number;
  status: BookingStatus;
  booking_name: string;
  phone?: string | null;
  special_person_name?: string | null;
  people: number;
  /** Kids (3-10 yrs); may be absent on older deployments. */
  kids?: number;
  plan_title: string;
  slot_description: string;
  occasion_name?: string | null;
  special_decor: string[];
  cakes: string[];
  combos: string[];
  name_on_cake?: string | null;
  cake_weight_half_kg?: number | null;
  led_name?: string | null;
  map_url?: string | null;
  discount_paise: number;
  total_paise: number;
  advance_paise?: number;
  amount_paid_paise?: number;
  amount_due_paise?: number;
  is_paid?: boolean;
  created_at: string;
}

/** Mirrors the API `PaymentRead`. */
export interface PaymentRead {
  id: number;
  booking_id: number;
  method: string;
  /** Where it was received; null for older payments. */
  channel?: string | null;
  amount_paise: number;
  received_at: string;
  recorded_by_user_id: number | null;
  provider: string | null;
  /** Which payment account took an online payment (null for manual). */
  provider_account?: string | null;
  provider_ref: string | null;
  note: string | null;
  reverses_payment_id: number | null;
  is_voided: boolean;
  voided_by_payment_id: number | null;
}

/** One priced add-on line in a breakdown. Mirrors the API `AddonLineRead`. */
export interface AddonLineRead {
  kind: string;
  item_id: number | null;
  name_snapshot: string;
  unit_price_paise: number;
  quantity: number;
  weight_half_kg: number | null;
  amount_paise: number;
  combo_base_paise: number | null;
  cake_upgrade_paise: number | null;
  led_upgrade_paise: number | null;
  /**
   * True for a cake line whose cost is already carried by a combo's cake
   * upgrade. It is 0-amount and recorded only so an edit can reconstruct the
   * cake selection; the summary should not render it as its own priced row.
   */
  absorbed_by_combo?: boolean;
}

/** Full server-computed price breakdown. Mirrors the API `PriceBreakdownRead`. */
export interface PriceBreakdownRead {
  plan_price_paise: number;
  extra_guest_paise: number;
  /** Kid-only portion of extra_guest_paise, for a "Kids" summary line. */
  kid_extra_guest_paise: number;
  addon_lines: AddonLineRead[];
  subtotal_paise: number;
  discount_paise: number;
  food_paise: number;
  other_paise: number;
  cleaning_paise: number;
  /** Flat admin-entered charge for extra time (0 when none). */
  extra_time_price_paise?: number;
  coupon_code: string | null;
  coupon_discount_paise: number;
  total_paise: number;
  /** Server-resolved advance payable (threshold rules, else plan fallback). */
  advance_paise: number;
  amount_paid_paise: number;
  amount_due_paise: number;
}
