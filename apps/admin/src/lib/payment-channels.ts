/**
 * Payment channels: where a payment was received. Shared by the booking screens
 * (recording a payment) and Analytics (Payment history).
 *
 * `cashfree` is written by the system for online payments only; staff choose
 * from the manual channels. A missing channel (older payments) reads as
 * "Not specified".
 */

export type PaymentChannel =
  | 'cash'
  | 'shop_qr'
  | 'pos'
  | 'advance_qr'
  | 'cashfree'
  | 'other';

/** Channels staff can pick by hand (everything except the gateway). */
export type ManualPaymentChannel = Exclude<PaymentChannel, 'cashfree'>;

export type PaymentMethodValue = 'cash' | 'upi' | 'card' | 'other';

/** The History filter also offers older payments that have no channel. */
export type PaymentChannelFilter = PaymentChannel | 'unspecified';

export const CHANNEL_LABELS: Record<PaymentChannelFilter, string> = {
  cash: 'Cash',
  shop_qr: 'Shop QR',
  pos: 'POS machine',
  advance_qr: 'Advance QR',
  cashfree: 'Cashfree online',
  other: 'Other',
  unspecified: 'Not specified',
};

/** Options for the Record payment dialog and the advance section. */
export const MANUAL_CHANNELS: ReadonlyArray<{ value: ManualPaymentChannel; label: string }> = [
  { value: 'cash', label: CHANNEL_LABELS.cash },
  { value: 'shop_qr', label: CHANNEL_LABELS.shop_qr },
  { value: 'pos', label: CHANNEL_LABELS.pos },
  { value: 'advance_qr', label: CHANNEL_LABELS.advance_qr },
  { value: 'other', label: CHANNEL_LABELS.other },
];

/** Chips on the Payment history tab, in a sensible order. */
export const FILTER_CHANNELS: ReadonlyArray<PaymentChannelFilter> = [
  'cash',
  'shop_qr',
  'pos',
  'advance_qr',
  'cashfree',
  'other',
  'unspecified',
];

/** The channel preselected when recording a payment by hand. */
export const DEFAULT_CHANNEL: ManualPaymentChannel = 'shop_qr';

/** The usual method for each channel; the user may still change the method. */
export const CHANNEL_DEFAULT_METHOD: Record<ManualPaymentChannel, PaymentMethodValue> = {
  cash: 'cash',
  shop_qr: 'upi',
  pos: 'card',
  advance_qr: 'upi',
  other: 'other',
};

/** Human label for a channel; empty or unknown values read as "Not specified". */
export function channelLabel(channel: string | null | undefined): string {
  if (!channel) {
    return CHANNEL_LABELS.unspecified;
  }
  return CHANNEL_LABELS[channel as PaymentChannelFilter] ?? channel;
}

/**
 * Methods worth choosing for each channel, only where it genuinely varies: a POS
 * machine takes card or UPI, and "Other" can be anything but cash. Every other
 * channel has one obvious method, so the form hides the Method field for it.
 * (Cash is never offered here: cash method and Cash channel go together.)
 */
const VARIABLE_METHODS: Partial<Record<ManualPaymentChannel, PaymentMethodValue[]>> = {
  pos: ['card', 'upi'],
  other: ['other', 'upi', 'card'],
};

/** The methods to offer for a channel, or null when the method is automatic. */
export function methodOptionsForChannel(
  channel: string | null | undefined,
): PaymentMethodValue[] | null {
  return VARIABLE_METHODS[channel as ManualPaymentChannel] ?? null;
}

/** The method to preset when the channel changes (unknown channels keep it). */
export function methodForChannel(channel: string): PaymentMethodValue | null {
  return CHANNEL_DEFAULT_METHOD[channel as ManualPaymentChannel] ?? null;
}
