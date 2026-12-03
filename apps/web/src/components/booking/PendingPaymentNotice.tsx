import { useEffect, useState } from 'react';
import { publicApi, type BookingStatus } from '../../lib/api';
import {
  cancelRefusal,
  formatCountdown,
  holdMsLeft,
  wasReleased,
} from '../../lib/payment-view';
import {
  forgetPendingBooking,
  readPendingBooking,
} from '../../lib/pending-booking';

/**
 * Shown at the top of the booking page when this browser has a booking that is
 * still waiting for its online payment (the customer went Back from the payment
 * page, or closed it). Offers to resume, or to give the slot up and choose
 * another, instead of leaving a blank form.
 */
export default function PendingPaymentNotice() {
  const [token, setToken] = useState<string | null>(null);
  const [status, setStatus] = useState<BookingStatus | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [cancelling, setCancelling] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [released, setReleased] = useState(false);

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
    setMessage(null);
    try {
      const result = await publicApi.cancelBooking(token);
      if (wasReleased(result.outcome)) {
        forgetPendingBooking();
        setReleased(true);
        setStatus(null);
      } else {
        setMessage(cancelRefusal(result.outcome));
      }
    } catch {
      setMessage('We could not release the slot just now. Please try again in a minute.');
    } finally {
      setCancelling(false);
    }
  }

  if (released) {
    return (
      <div
        role="status"
        aria-live="polite"
        className="mb-4 rounded-2xl border border-green-200 bg-green-50 p-4 text-sm text-green-900"
      >
        Your held slot has been released. You can choose a new slot below.
      </div>
    );
  }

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
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <a
          href={`/booking-status?token=${encodeURIComponent(token)}`}
          className="inline-block rounded-full bg-festive-hero px-6 py-2 font-semibold text-white shadow transition hover:scale-105"
        >
          Resume payment
        </a>
        <button
          type="button"
          onClick={() => void giveUp()}
          disabled={cancelling}
          className="rounded-full border border-amber-400 px-5 py-2 font-medium text-amber-900 transition hover:bg-amber-100 disabled:opacity-60"
        >
          {cancelling ? 'Releasing…' : 'Cancel and choose another slot'}
        </button>
      </div>
      {message ? <p className="mt-2 text-red-700">{message}</p> : null}
    </div>
  );
}
