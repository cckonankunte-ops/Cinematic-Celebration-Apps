import type { BookingRead } from './types';

interface OnlinePaymentNoticeProps {
  booking: Pick<BookingRead, 'payment_mode' | 'needs_refund' | 'status'>;
}

/**
 * Online-payment facts on the booking edit page: a label for bookings paid
 * online, and a warning when money arrived that the booking should not keep.
 */
export function OnlinePaymentNotice({ booking }: OnlinePaymentNoticeProps): JSX.Element | null {
  const online = booking.payment_mode === 'gateway';
  if (!online && !booking.needs_refund) {
    return null;
  }
  return (
    <div className="space-y-2">
      {online && (
        <p className="inline-block rounded bg-indigo-100 px-2 py-0.5 text-xs font-medium text-indigo-800">
          Paid online
        </p>
      )}
      {booking.needs_refund && (
        <div
          role="alert"
          className="rounded border border-red-300 bg-red-50 p-3 text-sm text-red-800"
        >
          <p className="font-semibold">Payment received that needs a refund</p>
          <p className="mt-1">
            This booking is {booking.status}, but an online payment is recorded on it. Refund it
            in the Cashfree dashboard, then void the payment below so the ledger matches.
          </p>
        </div>
      )}
    </div>
  );
}
