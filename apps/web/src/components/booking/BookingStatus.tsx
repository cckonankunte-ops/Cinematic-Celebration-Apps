import { useCallback, useEffect, useState } from 'react';
import {
  ApiError,
  publicApi,
  type BookingStatus as Status,
} from '../../lib/api';
import { openCheckout, toCheckoutMode } from '../../lib/cashfree';
import { formatDate, formatRupees } from '../../lib/formatters';
import {
  forgetPendingBooking,
  rememberPendingBooking,
  takePurchaseMarker,
} from '../../lib/pending-booking';
import { trackPurchase } from '../../lib/tracking/events';
import {
  cancelRefusal,
  formatCountdown,
  holdMsLeft,
  paymentBanner,
  shouldPoll,
  wasReleased,
} from '../../lib/payment-view';

const POLL_MS = 6000;

/**
 * Reads `?token=` from the URL and looks up a booking via
 * GET /public/bookings/{token}. Shows the status, derived amounts and, for
 * online bookings, the payment state (pay now, processing, failed, ended).
 */
export default function BookingStatus() {
  const [token, setToken] = useState<string | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [now, setNow] = useState(() => Date.now());
  const [paying, setPaying] = useState(false);
  const [payError, setPayError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [cancelMessage, setCancelMessage] = useState<string | null>(null);

  const load = useCallback(
    async (t: string, refresh: boolean): Promise<Status | null> => {
      try {
        const next = await publicApi.getBookingStatus(t, refresh);
        setStatus(next);
        setNow(Date.now());
        return next;
      } catch (err) {
        // A failed background refresh keeps the last known state on screen.
        setError((prev) =>
          prev ??
          (err instanceof ApiError && err.status === 404
            ? 'No booking found for that token.'
            : 'Could not load your booking. Please try again.'),
        );
        return null;
      }
    },
    [],
  );

  // First load. The server checks with the gateway when the customer returns.
  useEffect(() => {
    const t = new URLSearchParams(window.location.search).get('token');
    if (!t) {
      setError('No booking token provided.');
      setLoading(false);
      return;
    }
    setToken(t);
    let active = true;
    void load(t, true).finally(() => {
      if (active) {
        setLoading(false);
      }
    });
    return () => {
      active = false;
    };
  }, [load]);

  const polling = status !== null && shouldPoll(status, now);

  // Countdown tick while an online booking is waiting for payment.
  useEffect(() => {
    if (!polling) {
      return;
    }
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [polling]);

  // Ask again while a payment may still land.
  useEffect(() => {
    if (!polling || token === null) {
      return;
    }
    const id = window.setInterval(() => {
      void load(token, true);
    }, POLL_MS);
    return () => window.clearInterval(id);
  }, [polling, token, load]);

  // Forget the "paying" flag once the booking is settled either way.
  useEffect(() => {
    if (token !== null && status !== null && status.status !== 'pending') {
      forgetPendingBooking();
    }
  }, [token, status]);

  // Tell Meta once that the advance was paid, from the browser that paid it.
  useEffect(() => {
    if (token === null || status === null) {
      return;
    }
    const paidOnline =
      status.payment_mode === 'gateway' &&
      status.status === 'accepted' &&
      status.payment_state === 'paid' &&
      status.amount_paid_paise > 0;
    if (paidOnline && takePurchaseMarker(token)) {
      void trackPurchase(token, status.amount_paid_paise, status.plan_title);
    }
  }, [token, status]);

  async function startPayment(): Promise<void> {
    if (token === null) {
      return;
    }
    setPaying(true);
    setPayError(null);
    try {
      const checkout = await publicApi.payBooking(token);
      rememberPendingBooking(token);
      await openCheckout(
        checkout.payment_session_id,
        toCheckoutMode(checkout.gateway_mode),
      );
    } catch (err) {
      setPayError(
        err instanceof ApiError
          ? err.message
          : 'Could not open the payment page. Please try again.',
      );
      setPaying(false);
      if (token !== null) {
        void load(token, false);
      }
    }
  }

  async function giveUp(): Promise<void> {
    if (token === null) {
      return;
    }
    const sure = window.confirm(
      'Release this slot? You will need to book again if you change your mind.',
    );
    if (!sure) {
      return;
    }
    setCancelling(true);
    setCancelMessage(null);
    try {
      const result = await publicApi.cancelBooking(token);
      if (wasReleased(result.outcome)) {
        forgetPendingBooking();
      } else {
        setCancelMessage(cancelRefusal(result.outcome));
      }
      // Show what the server now says (released, or confirmed if it was paid).
      await load(token, false);
    } catch {
      setCancelMessage(
        'We could not release the slot just now. Please try again in a minute.',
      );
    } finally {
      setCancelling(false);
    }
  }

  if (loading) {
    return <p className="text-gray-500">Loading your booking…</p>;
  }
  if (error && !status) {
    return <p className="text-red-600">{error}</p>;
  }
  if (!status) {
    return null;
  }

  const badge: Record<string, string> = {
    pending: 'bg-amber-100 text-amber-800',
    accepted: 'bg-green-100 text-green-800',
    rejected: 'bg-red-100 text-red-800',
    expired: 'bg-gray-200 text-gray-600',
    cancelled: 'bg-gray-200 text-gray-600',
  };
  const banner = paymentBanner(status, now);
  const msLeft = holdMsLeft(status, now);

  return (
    <div className="animate-fade-up rounded-2xl bg-white p-6 shadow-sm">
      <div className="flex items-center gap-3">
        <h2 className="text-lg font-bold text-gray-900">Booking status</h2>
        <span
          className={`rounded-full px-3 py-1 text-xs font-semibold capitalize ${
            badge[status.status] ?? 'bg-gray-100 text-gray-700'
          }`}
        >
          {status.status}
        </span>
      </div>

      <PaymentNotice
        banner={banner}
        reference={status.booking_reference}
        advancePaise={status.advance_paise}
        countdown={formatCountdown(msLeft)}
        canPay={status.can_retry}
        paying={paying}
        payError={payError}
        onPay={() => void startPayment()}
        cancelling={cancelling}
        cancelMessage={cancelMessage}
        onCancel={() => void giveUp()}
      />

      <dl className="mt-4 space-y-2 text-sm">
        <Row label="Booking number" value={status.booking_reference} />
        <Row label="Name" value={status.booking_name} />
        <Row label="Plan" value={status.plan_title} />
        <Row label="Slot" value={status.slot_description} />
        <Row label="Date" value={formatDate(status.booking_date)} />
        <Row
          label="Guests"
          value={
            status.kids > 0
              ? `${status.people} + ${status.kids} kids`
              : String(status.people)
          }
        />
        <Row label="Total" value={formatRupees(status.total_paise)} />
        <Row label="Paid" value={formatRupees(status.amount_paid_paise)} />
        <Row
          label="Amount due"
          value={formatRupees(status.amount_due_paise)}
        />
        <Row label="Fully paid" value={status.is_paid ? 'Yes' : 'No'} />
      </dl>
    </div>
  );
}

interface NoticeProps {
  banner: ReturnType<typeof paymentBanner>;
  reference: string;
  advancePaise: number;
  countdown: string;
  canPay: boolean;
  paying: boolean;
  payError: string | null;
  onPay: () => void;
  cancelling: boolean;
  cancelMessage: string | null;
  onCancel: () => void;
}

function PaymentNotice({
  banner,
  reference,
  advancePaise,
  countdown,
  canPay,
  paying,
  payError,
  onPay,
  cancelling,
  cancelMessage,
  onCancel,
}: NoticeProps) {
  if (banner === 'none') {
    return null;
  }
  const amount = formatRupees(advancePaise);

  let tone = 'border-amber-200 bg-amber-50 text-amber-900';
  let title = '';
  let body = '';
  let button = '';

  if (banner === 'confirmed') {
    tone = 'border-green-200 bg-green-50 text-green-900';
    title = 'Payment received';
    body =
      `Your booking is confirmed. Your booking number is ${reference}. ` +
      'Your booking details are below. Please keep this page or note the number.';
  } else if (banner === 'processing') {
    title = 'Confirming your payment…';
    body =
      'This usually takes a few seconds. Please keep this page open. ' +
      'Do not pay again.';
  } else if (banner === 'failed') {
    tone = 'border-red-200 bg-red-50 text-red-900';
    title = 'Payment did not go through';
    body = `Your slot is held for ${countdown}. You can try again.`;
    button = 'Try again';
  } else if (banner === 'awaiting') {
    title = `Pay the ${amount} advance to confirm`;
    body = `Your slot is held for ${countdown}.`;
    button = `Pay ${amount}`;
  } else if (banner === 'released') {
    tone = 'border-gray-200 bg-gray-50 text-gray-800';
    title = 'This booking has been cancelled';
    body = 'The slot is free again. You can make a new booking any time.';
  } else {
    tone = 'border-gray-200 bg-gray-50 text-gray-800';
    title = 'The time to pay has ended';
    body =
      'If money was taken from your account, contact us with your booking ' +
      'reference. Otherwise please make a new booking.';
  }

  return (
    <div
      role="status"
      aria-live="polite"
      className={`mt-4 rounded-xl border p-4 text-sm ${tone}`}
    >
      <p className="font-semibold">{title}</p>
      <p className="mt-1">{body}</p>
      {button !== '' && canPay ? (
        <button
          type="button"
          onClick={onPay}
          disabled={paying}
          className="mt-3 rounded-full bg-festive-hero px-6 py-2 font-semibold text-white shadow transition hover:scale-105 disabled:opacity-60"
        >
          {paying ? 'Opening payment…' : button}
        </button>
      ) : null}
      {button !== '' && canPay ? (
        <button
          type="button"
          onClick={onCancel}
          disabled={cancelling || paying}
          className="ml-3 mt-3 rounded-full border border-gray-400 px-5 py-2 font-medium text-gray-800 transition hover:bg-white disabled:opacity-60"
        >
          {cancelling ? 'Releasing…' : 'Cancel and choose another slot'}
        </button>
      ) : null}
      {banner === 'released' ? (
        <a
          href="/book"
          className="mt-3 inline-block rounded-full bg-festive-hero px-6 py-2 font-semibold text-white shadow transition hover:scale-105"
        >
          Make a new booking
        </a>
      ) : null}
      {payError ? <p className="mt-2 text-red-700">{payError}</p> : null}
      {cancelMessage ? <p className="mt-2 text-red-700">{cancelMessage}</p> : null}
    </div>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between">
      <dt className="text-gray-500">{label}</dt>
      <dd className="font-medium">{value}</dd>
    </div>
  );
}
