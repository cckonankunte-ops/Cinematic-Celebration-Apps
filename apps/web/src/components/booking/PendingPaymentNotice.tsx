import { useEffect, useState } from 'react';
import { publicApi, type BookingStatus } from '../../lib/api';
import { formatCountdown, holdMsLeft } from '../../lib/payment-view';
import {
  forgetPendingBooking,
  readPendingBooking,
} from '../../lib/pending-booking';

/**
 * Shown at the top of the booking page when this browser has a booking that is
 * still waiting for its online payment (the customer went Back from the payment
 * page, or closed it). Offers to resume instead of leaving a blank form.
 */
export default function PendingPaymentNotice() {
  const [token, setToken] = useState<string | null>(null);
  const [status, setStatus] = useState<BookingStatus | null>(null);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const saved = readPendingBooking();
    if (!saved) {
      return;
    }
    let active = true;
    publicApi
      .getBookingStatus(saved, true)
      .then((s) => {
        if (!active) {
          return;
        }
        const waiting =
          s.payment_mode === 'gateway' &&
          s.status === 'pending' &&
          s.payment_state !== 'paid' &&
          holdMsLeft(s, Date.now()) > 0;
        if (waiting) {
          setToken(saved);
          setStatus(s);
          setNow(Date.now());
        } else {
          // Paid, expired or unknown: nothing left to resume.
          forgetPendingBooking();
        }
      })
      .catch(() => {
        // Could not check: say nothing rather than show something wrong.
      });
    return () => {
      active = false;
    };
  }, []);

  const msLeft = status ? holdMsLeft(status, now) : 0;
  const waiting = status !== null && msLeft > 0;

  useEffect(() => {
    if (!waiting) {
      return;
    }
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [waiting]);

  // The hold ran out while the page was open.
  useEffect(() => {
    if (status !== null && msLeft === 0) {
      forgetPendingBooking();
    }
  }, [status, msLeft]);

  if (!status || !token || !waiting) {
    return null;
  }

  return (
    <div
      role="status"
      aria-live="polite"
      className="mb-4 rounded-2xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900"
    >
      <p className="font-semibold">You have a booking waiting for payment</p>
      <p className="mt-1">
        {status.booking_reference}: your slot is held for{' '}
        {formatCountdown(msLeft)}. Complete the payment to confirm it.
      </p>
      <a
        href={`/booking-status?token=${encodeURIComponent(token)}`}
        className="mt-3 inline-block rounded-full bg-festive-hero px-6 py-2 font-semibold text-white shadow transition hover:scale-105"
      >
        Resume payment
      </a>
    </div>
  );
}
