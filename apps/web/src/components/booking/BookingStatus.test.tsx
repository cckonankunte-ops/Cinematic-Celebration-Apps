import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import BookingStatus from './BookingStatus';
import { publicApi, type BookingStatus as Status } from '../../lib/api';
import { rememberPendingBooking, takePurchaseMarker } from '../../lib/pending-booking';
import * as events from '../../lib/tracking/events';

function setToken(token: string): void {
  // jsdom lets us override the search string used by the component.
  window.history.pushState({}, '', `/booking-status?token=${token}`);
}

const sampleStatus: Status = {
  booking_reference: 'CC-HUL-20251225-AB12',
  status: 'accepted',
  booking_name: 'Priya S',
  plan_title: 'Starlight Package',
  slot_description: '9 AM - 12 PM',
  booking_date: '2025-12-25',
  people: 4,
  kids: 0,
  total_paise: 450000,
  amount_paid_paise: 50000,
  amount_due_paise: 400000,
  is_paid: false,
  payment_mode: 'manual',
  payment_state: 'none',
  advance_paise: 50000,
  hold_expires_at: null,
  can_retry: false,
  payment_in_progress: false,
};

describe('BookingStatus', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders the fetched booking status and derived amounts', async () => {
    setToken('k3Jx9Qm2Lp7Zt1Rv');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(sampleStatus);

    render(<BookingStatus />);

    await waitFor(() =>
      expect(screen.getByText('Booking status')).toBeInTheDocument(),
    );
    // The status now renders as a colored badge (e.g. "accepted").
    expect(screen.getByText('accepted')).toBeInTheDocument();
    expect(screen.getByText('Starlight Package')).toBeInTheDocument();
    expect(screen.getByText('9 AM - 12 PM')).toBeInTheDocument();
    // Total ₹4,500.00 derived from 450000 paise.
    expect(screen.getByText('₹4,500.00')).toBeInTheDocument();
  });

  it('shows an error when no token is present', async () => {
    window.history.pushState({}, '', '/booking-status');
    render(<BookingStatus />);
    await waitFor(() =>
      expect(screen.getByText(/no booking token/i)).toBeInTheDocument(),
    );
  });
});

describe('BookingStatus online payment', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  const online = (over: Partial<Status>): Status => ({
    ...sampleStatus,
    status: 'pending',
    payment_mode: 'gateway',
    payment_state: 'awaiting',
    hold_expires_at: new Date(Date.now() + 10 * 60_000).toISOString(),
    can_retry: true,
    ...over,
  });

  it('offers to pay while the slot is held', async () => {
    setToken('tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(online({}));
    render(<BookingStatus />);
    expect(
      await screen.findByRole('button', { name: /pay ₹500/i }),
    ).toBeInTheDocument();
  });

  it('offers to try again after a failed payment', async () => {
    setToken('tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(
      online({ payment_state: 'failed' }),
    );
    render(<BookingStatus />);
    expect(await screen.findByText(/did not go through/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /try again/i })).toBeInTheDocument();
  });

  it('shows confirming (and no pay button) while a payment is under way', async () => {
    setToken('tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(
      online({ payment_in_progress: true }),
    );
    render(<BookingStatus />);
    expect(await screen.findByText(/confirming your payment/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /pay/i })).not.toBeInTheDocument();
  });

  it('still offers to pay after the customer went Back without paying', async () => {
    setToken('tok');
    // The browser remembers a checkout was opened, but the gateway has no attempt.
    window.localStorage.setItem('cc_pending_booking', 'tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(online({}));
    render(<BookingStatus />);
    expect(await screen.findByRole('button', { name: /pay ₹500/i })).toBeInTheDocument();
    expect(screen.queryByText(/confirming your payment/i)).not.toBeInTheDocument();
  });

  it('shows payment received for a paid booking', async () => {
    setToken('tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(
      online({ status: 'accepted', payment_state: 'paid', can_retry: false }),
    );
    render(<BookingStatus />);
    expect(await screen.findByText(/payment received/i)).toBeInTheDocument();
    // States the booking is confirmed with its number; promises no email or message.
    const notice = screen.getByRole('status');
    expect(notice).toHaveTextContent(/your booking is confirmed/i);
    expect(notice).toHaveTextContent('CC-HUL-20251225-AB12');
    expect(notice).not.toHaveTextContent(/email/i);
  });

  it('lets the customer give the slot up and shows it is released', async () => {
    setToken('tok');
    vi.spyOn(publicApi, 'getBookingStatus')
      .mockResolvedValueOnce(online({}))
      .mockResolvedValue(online({ status: 'cancelled', can_retry: false }));
    const cancel = vi
      .spyOn(publicApi, 'cancelBooking')
      .mockResolvedValue({ outcome: 'released' });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<BookingStatus />);

    fireEvent.click(
      await screen.findByRole('button', { name: /cancel and choose another slot/i }),
    );

    expect(await screen.findByText(/this booking has been cancelled/i)).toBeInTheDocument();
    expect(cancel).toHaveBeenCalledWith('tok');
    expect(screen.getByRole('link', { name: /make a new booking/i })).toHaveAttribute(
      'href',
      '/book',
    );
  });

  it('explains why a booking cannot be cancelled and keeps the hold', async () => {
    setToken('tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(online({}));
    vi.spyOn(publicApi, 'cancelBooking').mockResolvedValue({ outcome: 'in_progress' });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<BookingStatus />);

    fireEvent.click(
      await screen.findByRole('button', { name: /cancel and choose another slot/i }),
    );

    expect(await screen.findByText(/being processed/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /pay ₹500/i })).toBeInTheDocument();
  });

  it('shows nothing extra for a manual booking', async () => {
    setToken('tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(sampleStatus);
    render(<BookingStatus />);
    await screen.findByText('Booking status');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});

describe('BookingStatus Meta Purchase', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  const paid = (over: Partial<Status> = {}): Status => ({
    ...sampleStatus,
    status: 'accepted',
    payment_mode: 'gateway',
    payment_state: 'paid',
    amount_paid_paise: 50000,
    ...over,
  });

  it('reports the Purchase once, from the browser that paid', async () => {
    setToken('tok');
    rememberPendingBooking('tok');
    const purchase = vi.spyOn(events, 'trackPurchase').mockResolvedValue(true);
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(paid());

    const { unmount } = render(<BookingStatus />);
    await screen.findByText(/payment received/i);
    expect(purchase).toHaveBeenCalledTimes(1);
    expect(purchase).toHaveBeenCalledWith('tok', 50000, 'Starlight Package');
    unmount();

    // Opening the same page again (refresh, bookmark) does not report it again.
    render(<BookingStatus />);
    await screen.findByText(/payment received/i);
    expect(purchase).toHaveBeenCalledTimes(1);
  });

  it('does not report a Purchase for someone who did not just pay here', async () => {
    setToken('tok');
    const purchase = vi.spyOn(events, 'trackPurchase').mockResolvedValue(true);
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(paid());

    render(<BookingStatus />);
    await screen.findByText(/payment received/i);

    expect(purchase).not.toHaveBeenCalled();
  });

  it('does not report a Purchase before the payment is confirmed', async () => {
    setToken('tok');
    rememberPendingBooking('tok');
    const purchase = vi.spyOn(events, 'trackPurchase').mockResolvedValue(true);
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(
      paid({
        status: 'pending',
        payment_state: 'awaiting',
        amount_paid_paise: 0,
        can_retry: true,
        hold_expires_at: new Date(Date.now() + 10 * 60_000).toISOString(),
      }),
    );

    render(<BookingStatus />);
    await screen.findByRole('button', { name: /pay ₹500/i });

    expect(purchase).not.toHaveBeenCalled();
    // The marker is kept, so the Purchase can still be reported once it is paid.
    expect(takePurchaseMarker('tok')).toBe(true);
  });

  it('does not report a Purchase for a manual booking', async () => {
    setToken('tok');
    rememberPendingBooking('tok');
    const purchase = vi.spyOn(events, 'trackPurchase').mockResolvedValue(true);
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(
      paid({ payment_mode: 'manual', payment_state: 'none' }),
    );

    render(<BookingStatus />);
    await screen.findByText('Booking status');

    expect(purchase).not.toHaveBeenCalled();
  });
});
