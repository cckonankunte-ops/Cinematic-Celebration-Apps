import { useEffect, useRef, useState } from 'react';
import type { BookingResult } from '../../lib/api';
import { openCheckout, toCheckoutMode } from '../../lib/cashfree';
import { formatRupees } from '../../lib/formatters';
import { rememberPendingBooking } from '../../lib/pending-booking';

interface Props {
  result: BookingResult;
}

/**
 * Shown right after a booking that is paid online. It opens the hosted
 * checkout straight away; if that fails, the customer can retry here or from
 * the booking-status page (the slot stays held meanwhile).
 */
export default function OnlinePayment({ result }: Props) {
  const [failed, setFailed] = useState(false);
  const [opening, setOpening] = useState(true);
  const started = useRef(false);

  async function open(): Promise<void> {
    if (!result.payment_session_id) {
      setFailed(true);
      setOpening(false);
      return;
    }
    setOpening(true);
    setFailed(false);
    try {
      window.sessionStorage.setItem(`cc_paying_${result.booking_token}`, '1');
      rememberPendingBooking(result.booking_token);
      await openCheckout(
        result.payment_session_id,
        toCheckoutMode(result.gateway_mode),
      );
    } catch {
      setFailed(true);
      setOpening(false);
    }
  }

  useEffect(() => {
    if (started.current) {
      return;
    }
    started.current = true;
    void open();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- run once
  }, []);

  const amount = formatRupees(result.online_amount_paise ?? result.advance_paise);
  const statusHref = `/booking-status?token=${encodeURIComponent(result.booking_token)}`;

  return (
    <div className="animate-pop rounded-3xl border border-festive-mint/40 bg-white p-8 text-center shadow-lg">
      <div className="text-5xl">🔒</div>
      <h2 className="mt-3 text-2xl font-extrabold text-gradient">
        Pay {amount} to confirm your booking
      </h2>
      <p className="mt-3 text-sm text-gray-600" role="status" aria-live="polite">
        {failed
          ? 'We could not open the payment page. Your slot is held for a few minutes.'
          : opening
            ? 'Opening the secure payment page…'
            : ''}
      </p>
      {failed ? (
        <button
          type="button"
          onClick={() => void open()}
          className="mt-4 rounded-full bg-festive-hero px-7 py-3 font-semibold text-white shadow transition hover:scale-105"
        >
          Pay {amount}
        </button>
      ) : null}
      <p className="mt-4 text-sm text-gray-500">
        <a className="underline" href={statusHref}>
          Go to my booking page
        </a>
      </p>
    </div>
  );
}
