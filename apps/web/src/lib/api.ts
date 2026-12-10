/**
 * Tiny typed fetch client for the public API.
 *
 * The customer site is a STATIC build; these calls run at RUNTIME inside React
 * islands in the browser. Public routes need no auth/cookies, so we keep the
 * client minimal (no credentials). The base URL comes from the PUBLIC_ env var
 * so it can differ per environment without a code change.
 */

import type { Landing } from './landing';

const BASE_URL: string =
  import.meta.env.PUBLIC_API_BASE_URL ?? 'http://localhost:8000';

/** Shape of the API error envelope: `{ error: { code, message } }`. */
export interface ApiErrorBody {
  error: { code: string; message: string };
}

/** Thrown for any non-2xx API response. */
export class ApiError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(code: string, message: string, status: number) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
  }
}

/** Absolute API URL for a path (exported for keepalive calls outside `api`). */
export function buildUrl(path: string): string {
  if (path.startsWith('http://') || path.startsWith('https://')) {
    return path;
  }
  const base = BASE_URL.replace(/\/+$/, '');
  const suffix = path.startsWith('/') ? path : `/${path}`;
  return `${base}${suffix}`;
}

function isErrorBody(value: unknown): value is ApiErrorBody {
  if (typeof value !== 'object' || value === null) {
    return false;
  }
  const maybe = value as { error?: unknown };
  if (typeof maybe.error !== 'object' || maybe.error === null) {
    return false;
  }
  const err = maybe.error as { code?: unknown; message?: unknown };
  return typeof err.code === 'string' && typeof err.message === 'string';
}

async function parseBody(response: Response): Promise<unknown> {
  const text = await response.text();
  if (text.length === 0) {
    return undefined;
  }
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

async function request<TResponse>(
  method: string,
  path: string,
  body?: unknown,
): Promise<TResponse> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const init: RequestInit = { method, headers };
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }

  const response = await fetch(buildUrl(path), init);
  const parsed = await parseBody(response);

  if (!response.ok) {
    if (isErrorBody(parsed)) {
      throw new ApiError(parsed.error.code, parsed.error.message, response.status);
    }
    throw new ApiError(
      'UNKNOWN',
      `Request failed with status ${response.status}`,
      response.status,
    );
  }

  return parsed as TResponse;
}

export const api = {
  get<TResponse>(path: string): Promise<TResponse> {
    return request<TResponse>('GET', path);
  },
  post<TResponse>(path: string, body?: unknown): Promise<TResponse> {
    return request<TResponse>('POST', path, body);
  },
};

const PUBLIC = '/api/v1/public';

// ---------------------------------------------------------------------------
// Types mirroring the backend public contract (schemas/catalog.py, booking.py).
// ---------------------------------------------------------------------------

export interface Location {
  id: number;
  name: string;
  slug: string;
  address: string | null;
  phone: string | null;
  /** Branch WhatsApp number (10 digits); WhatsApp links fall back to `phone`. */
  whatsapp_phone?: string | null;
  /** Google Maps share link for the branch (shown on Locations/Contact). */
  map_url?: string | null;
  /** 'slot' (pick a configured slot) | 'open' (pick start + duration). */
  booking_mode?: 'slot' | 'open';
  /** True when this branch takes the advance online. */
  online_payment?: boolean;
}

/**
 * A customer-facing coupon offer for the home-page showcase. Mirrors the
 * backend `PublicOfferRead` (schemas/coupon.py): only safe, display fields —
 * never value, cap, usage limits, or percentage-base internals. Dates are
 * `YYYY-MM-DD` or null (open-ended validity).
 */
export interface PublicOffer {
  code: string;
  name: string | null;
  description: string | null;
  /** Branch this offer belongs to (coupons are per-branch). */
  location_name: string;
  effective_from: string | null;
  effective_to: string | null;
}

/** A bookable duration for a plan (open mode) + its base price/advance. */
export interface PlanDuration {
  duration_minutes: number;
  price_paise: number;
  advance_paise: number;
}

/** A candidate open-mode start time + whether it's bookable. */
export interface OpenStart {
  start_time: string; // IST "HH:MM:SS"
  is_available: boolean;
}

export interface Plan {
  id: number;
  location_id: number;
  title: string;
  description: string | null;
  details: string | null;
  plan_type: number;
  /** plan.price_paise (list price before discount). */
  list_price_paise: number;
  /** Actual chargeable price (discount already applied server-side). */
  price_paise: number;
  people_allowed: number;
  max_people_allowed: number;
  extra_guest_paise: number;
  advance_paise: number;
  gallery_urls: string[];
}

export interface Slot {
  id: number;
  plan_id: number;
  description: string;
  /** IST "HH:MM:SS" (null for legacy rows); length in minutes. */
  start_time: string | null;
  duration_minutes: number | null;
  show_combos: boolean;
  sort_order: number;
}

/**
 * A slot annotated with whether it can still be booked for a location/date.
 * `is_available` is false when an active booking already holds it; the UI
 * renders those greyed-out and non-selectable. Returned by `availableSlots`.
 */
export interface SlotAvailability extends Slot {
  is_available: boolean;
}

export interface Cake {
  id: number;
  description: string;
  price_paise: number;
  image_url: string;
}

/** Special-decor grouping category (stored lowercase). */
export type DecorCategory = 'extra_decoration' | 'gifts' | 'special_service';

export interface SpecialDecor {
  id: number;
  name: string;
  description: string;
  price_paise: number;
  image_url: string;
  sort_order: number;
  /** Grouping category; defaults to extra_decoration for legacy rows. */
  category: DecorCategory;
}

export interface Combo {
  id: number;
  name: string;
  description: string;
  price_paise: number;
  image_url: string;
  /** Compare-at "worth" in paise (null when unset). Display-only. */
  worth_paise: number | null;
  /** Server-computed max(0, worth - price). Display-only. */
  savings_paise: number;
}

export interface Occasion {
  id: number;
  name: string;
}

/** A decor selection: an item id plus how many of it to add. */
export interface DecorSelection {
  id: number;
  quantity: number;
}

/** A combo selection: just the item id (no quantity — combos are singular). */
export interface ComboSelection {
  id: number;
}

/** Request body for POST /public/bookings (IDs + details only — no money). */
export interface BookingCreate {
  location_id: number;
  plan_id: number;
  /** Slot mode sends slot_id; open mode sends start_time + duration_minutes. */
  slot_id?: number;
  start_time?: string; // "HH:MM" (open mode)
  duration_minutes?: number;
  booking_date: string;
  booking_name: string;
  /** Email is now OPTIONAL on the public contract. */
  email?: string;
  /** Phone is now REQUIRED (valid Indian mobile, validated server-side). */
  phone: string;
  special_person_name?: string;
  name_on_cake?: string;
  message?: string;
  /** Adults (above 10 yrs); must be >= 1. */
  people: number;
  /** Kids (3-10 yrs); >= 0. Total guests = people + kids. */
  kids?: number;
  occasion_id?: number;
  cake_id?: number;
  /** Cake weight in half-kg units (int >= 1). */
  cake_weight_half_kg?: number;
  led_name?: string;
  coupon_code?: string;
  special_decor: DecorSelection[];
  combos: ComboSelection[];
  /** Step 1 lead token (lead-crm R2.8); links the booking to its lead. */
  lead_token?: string;
  /**
   * Token of the booking this browser was paying for. Starting a new booking
   * gives that hold up (when safe), so a customer never blocks two slots.
   */
  replaces_token?: string;
  /** Browser details for Meta matching (see `lib/tracking/meta-context.ts`). */
  meta?: MetaIn;
}

/** Browser details sent so a server Meta event matches this visitor (no contact details). */
export interface MetaIn {
  fbp?: string;
  fbc?: string;
  source_url?: string;
}

/** Landing attribution sent with leads (see `lib/landing.ts`). */
export type AttributionIn = Landing | null;

/** POST /public/leads: booking wizard Step 1 (lead-crm R2). */
export interface WebsiteLeadIn {
  lead_token?: string;
  location_id: number;
  phone: string;
  name?: string;
  preferred_date?: string;
  plan_id?: number;
  start_time?: string;
  duration_minutes?: number;
  guests?: number;
  attribution?: AttributionIn;
  meta?: MetaIn;
}

export interface LeadTokenOut {
  lead_token: string;
  /** This person's one Meta Lead id; the browser pixel uses it as its event id. */
  lead_event_id?: string | null;
}

/** POST /public/enquiries: homepage and contact page forms (lead-crm R3). */
export interface EnquiryIn {
  source: 'homepage_form' | 'contact_form';
  location_id: number;
  phone: string;
  name: string;
  preferred_date?: string;
  message?: string;
  email?: string;
  /** Honeypot: hidden from people, so only bots fill it. */
  website?: string;
  attribution?: AttributionIn;
  meta?: MetaIn;
}

export interface OkOut {
  message: string;
}

/** POST /public/enquiries answer. No `lead_event_id` (null) means: fire no Lead. */
export interface EnquiryOut extends OkOut {
  lead_event_id?: string | null;
}

/**
 * Request body for POST /public/bookings/preview. Mirrors the priced inputs of
 * a booking but accepts NO money fields — the server forces discount 0 for the
 * public preview and returns the authoritative breakdown.
 */
export interface PublicPreviewRequest {
  location_id: number;
  plan_id: number;
  slot_id?: number;
  start_time?: string;
  duration_minutes?: number;
  booking_date: string;
  people: number;
  kids?: number;
  cake_id?: number;
  cake_weight_half_kg?: number;
  special_decor: DecorSelection[];
  combos: ComboSelection[];
  led_name?: string;
  occasion_id?: number;
  coupon_code?: string;
}

/** One priced add-on/combo/cake line in a price breakdown. */
export interface AddonLineRead {
  kind: string;
  item_id: number;
  name_snapshot: string;
  unit_price_paise: number;
  quantity: number;
  weight_half_kg: number | null;
  amount_paise: number;
  combo_base_paise: number | null;
  cake_upgrade_paise: number | null;
  led_upgrade_paise: number | null;
}

/**
 * Authoritative server-computed price breakdown (same shape as the admin
 * breakdown). All money is integer paise.
 */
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
  coupon_code: string | null;
  coupon_discount_paise: number;
  total_paise: number;
  /** Server-resolved advance payable (threshold rules, else plan fallback). */
  advance_paise: number;
  amount_paid_paise: number;
  amount_due_paise: number;
}

export interface BookingResult {
  booking_token: string;
  advance_paise: number;
  payment_instructions: string;
  /** 'gateway' = pay online now; 'manual' = pay by UPI and staff confirm. */
  payment_mode: 'manual' | 'gateway';
  payment_session_id: string | null;
  /** sandbox | production (what the checkout SDK needs). */
  gateway_mode: string | null;
  online_amount_paise: number | null;
  hold_expires_at: string | null;
  /** True when online payment was expected but could not start. */
  gateway_unavailable: boolean;
  /** This person's one Meta Lead id (same as Step 1's when linked). */
  lead_event_id?: string | null;
}

/** What happened when a held online booking was given up. */
export type CancelOutcome =
  | 'released'
  | 'already_released'
  | 'paid'
  | 'in_progress'
  | 'money_recorded'
  | 'not_online';

/** POST /public/bookings/{token}/cancel */
export interface CancelResult {
  outcome: CancelOutcome;
}

/** POST /public/bookings/{token}/pay */
export interface PaymentCheckout {
  payment_session_id: string;
  gateway_mode: string;
  amount_paise: number;
  expires_at: string;
}

export interface BookingStatus {
  /** The booking number customers quote (for example CC-HUL-20261222-AB12). */
  booking_reference: string;
  status: string;
  booking_name: string;
  plan_title: string;
  slot_description: string;
  booking_date: string;
  /** Adults (above 10 yrs). */
  people: number;
  /** Kids (3-10 yrs). */
  kids: number;
  total_paise: number;
  amount_paid_paise: number;
  amount_due_paise: number;
  is_paid: boolean;
  payment_mode: 'manual' | 'gateway';
  /** none (manual) | awaiting | failed | paid */
  payment_state: 'none' | 'awaiting' | 'failed' | 'paid';
  advance_paise: number;
  hold_expires_at: string | null;
  can_retry: boolean;
  /** A payment attempt is under way at the gateway (known after a refresh). */
  payment_in_progress: boolean;
}

export interface ContactCreate {
  name: string;
  phone: string;
  email: string;
  message: string;
}

export interface ContactResult {
  message: string;
}

// ---------------------------------------------------------------------------
// Typed endpoint helpers.
// ---------------------------------------------------------------------------

export const publicApi = {
  listLocations(): Promise<Location[]> {
    return api.get<Location[]>(`${PUBLIC}/locations`);
  },
  listPlans(locationId: number): Promise<Plan[]> {
    return api.get<Plan[]>(`${PUBLIC}/locations/${locationId}/plans`);
  },
  listSlots(planId: number): Promise<Slot[]> {
    return api.get<Slot[]>(`${PUBLIC}/plans/${planId}/slots`);
  },
  availableSlots(
    planId: number,
    locationId: number,
    bookingDate: string,
  ): Promise<SlotAvailability[]> {
    return api.post<SlotAvailability[]>(
      `${PUBLIC}/plans/${planId}/available-slots`,
      {
        location_id: locationId,
        booking_date: bookingDate,
      },
    );
  },
  planDurations(planId: number): Promise<PlanDuration[]> {
    return api.get<PlanDuration[]>(`${PUBLIC}/plans/${planId}/durations`);
  },
  openAvailability(
    planId: number,
    locationId: number,
    bookingDate: string,
    durationMinutes: number,
  ): Promise<OpenStart[]> {
    return api.post<OpenStart[]>(`${PUBLIC}/plans/${planId}/open-availability`, {
      location_id: locationId,
      booking_date: bookingDate,
      duration_minutes: durationMinutes,
    });
  },
  gallery(planId: number): Promise<string[]> {
    return api.get<string[]>(`${PUBLIC}/plans/${planId}/gallery`);
  },
  listCakes(locationId: number): Promise<Cake[]> {
    return api.get<Cake[]>(`${PUBLIC}/locations/${locationId}/cakes`);
  },
  listSpecialDecor(locationId: number): Promise<SpecialDecor[]> {
    return api.get<SpecialDecor[]>(
      `${PUBLIC}/locations/${locationId}/special-decor`,
    );
  },
  listCombos(locationId: number): Promise<Combo[]> {
    return api.get<Combo[]>(`${PUBLIC}/locations/${locationId}/combos`);
  },
  listOccasions(locationId: number): Promise<Occasion[]> {
    return api.get<Occasion[]>(`${PUBLIC}/locations/${locationId}/occasions`);
  },
  createBooking(body: BookingCreate): Promise<BookingResult> {
    return api.post<BookingResult>(`${PUBLIC}/bookings`, body);
  },
  previewBooking(body: PublicPreviewRequest): Promise<PriceBreakdownRead> {
    return api.post<PriceBreakdownRead>(`${PUBLIC}/bookings/preview`, body);
  },
  /** `refresh` asks the payment gateway first (used after checkout). */
  getBookingStatus(token: string, refresh = false): Promise<BookingStatus> {
    const query = refresh ? '?refresh=true' : '';
    return api.get<BookingStatus>(
      `${PUBLIC}/bookings/${encodeURIComponent(token)}${query}`,
    );
  },
  cancelBooking(token: string): Promise<CancelResult> {
    return api.post<CancelResult>(
      `${PUBLIC}/bookings/${encodeURIComponent(token)}/cancel`,
    );
  },
  payBooking(token: string): Promise<PaymentCheckout> {
    return api.post<PaymentCheckout>(
      `${PUBLIC}/bookings/${encodeURIComponent(token)}/pay`,
    );
  },
  submitContact(body: ContactCreate): Promise<ContactResult> {
    return api.post<ContactResult>(`${PUBLIC}/contact`, body);
  },
  createLead(body: WebsiteLeadIn): Promise<LeadTokenOut> {
    return api.post<LeadTokenOut>(`${PUBLIC}/leads`, body);
  },
  submitEnquiry(body: EnquiryIn): Promise<EnquiryOut> {
    return api.post<EnquiryOut>(`${PUBLIC}/enquiries`, body);
  },
  listOffers(): Promise<PublicOffer[]> {
    return api.get<PublicOffer[]>(`${PUBLIC}/offers`);
  },
};
