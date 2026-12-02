import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import PendingPaymentNotice from './PendingPaymentNotice';
import { publicApi, type BookingStatus } from '../../lib/api';
import { readPendingBooking, rememberPendingBooking } from '../../lib/pending-booking';

function status(over: Partial<BookingStatus> = {}): BookingStatus {
  return {
    booking_reference: 'CC-HUL-20261225-AB12',
    status: 'pending',
    booking_name: 'Priya',
    plan_title: 'Plan',
    slot_description: 'Slot',
    booking_date: '2026-12-25',
    people: 2,
    kids: 0,
    total_paise: 400000,
    amount_paid_paise: 0,
    amount_due_paise: 400000,
    is_paid: false,
    payment_mode: 'gateway',
    payment_state: 'awaiting',
    advance_paise: 50000,
    hold_expires_at: new Date(Date.now() + 10 * 60_000).toISOString(),
    can_retry: true,
    payment_in_progress: false,
    ...over,
  };
}

describe('PendingPaymentNotice', () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => vi.restoreAllMocks());

  it('shows nothing when no booking is being paid', () => {
    const spy = vi.spyOn(publicApi, 'getBookingStatus');
    const { container } = render(<PendingPaymentNotice />);
    expect(container).toBeEmptyDOMElement();
    expect(spy).not.toHaveBeenCalled();
  });

  it('offers to resume a booking that is still waiting for payment', async () => {
    rememberPendingBooking('tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(status());
    render(<PendingPaymentNotice />);

    const link = await screen.findByRole('link', { name: /resume payment/i });
    expect(link).toHaveAttribute('href', '/booking-status?token=tok');
    expect(screen.getByText(/waiting for payment/i)).toBeInTheDocument();
    expect(screen.getByText(/CC-HUL-20261225-AB12/)).toBeInTheDocument();
  });

  it.each([
    ['paid', { status: 'accepted', payment_state: 'paid' as const }],
    ['expired', { status: 'expired' }],
    ['past its hold', { hold_expires_at: new Date(Date.now() - 1000).toISOString() }],
    ['a manual booking', { payment_mode: 'manual' as const, payment_state: 'none' as const }],
  ])('forgets a booking that is %s', async (_label, over) => {
    rememberPendingBooking('tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(status(over));
    render(<PendingPaymentNotice />);

    await waitFor(() => expect(readPendingBooking()).toBeNull());
    expect(screen.queryByRole('link', { name: /resume payment/i })).not.toBeInTheDocument();
  });

  describe('giving the slot up', () => {
    const cancelButton = () =>
      screen.findByRole('button', { name: /cancel and choose another slot/i });

    it('releases the slot when the customer confirms', async () => {
      rememberPendingBooking('tok');
      vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(status());
      const cancel = vi
        .spyOn(publicApi, 'cancelBooking')
        .mockResolvedValue({ outcome: 'released' });
      vi.spyOn(window, 'confirm').mockReturnValue(true);
      render(<PendingPaymentNotice />);

      fireEvent.click(await cancelButton());

      expect(await screen.findByText(/has been released/i)).toBeInTheDocument();
      expect(cancel).toHaveBeenCalledWith('tok');
      expect(readPendingBooking()).toBeNull();
      expect(screen.queryByRole('link', { name: /resume payment/i })).not.toBeInTheDocument();
    });

    it('does nothing when the customer says no', async () => {
      rememberPendingBooking('tok');
      vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(status());
      const cancel = vi.spyOn(publicApi, 'cancelBooking');
      vi.spyOn(window, 'confirm').mockReturnValue(false);
      render(<PendingPaymentNotice />);

      fireEvent.click(await cancelButton());

      expect(cancel).not.toHaveBeenCalled();
      expect(screen.getByRole('link', { name: /resume payment/i })).toBeInTheDocument();
    });

    it('explains why a payment under way cannot be cancelled', async () => {
      rememberPendingBooking('tok');
      vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(status());
      vi.spyOn(publicApi, 'cancelBooking').mockResolvedValue({ outcome: 'in_progress' });
      vi.spyOn(window, 'confirm').mockReturnValue(true);
      render(<PendingPaymentNotice />);

      fireEvent.click(await cancelButton());

      expect(await screen.findByText(/being processed/i)).toBeInTheDocument();
      expect(readPendingBooking()).toBe('tok');
      expect(screen.getByRole('link', { name: /resume payment/i })).toBeInTheDocument();
    });

    it('says so when the release could not be done', async () => {
      rememberPendingBooking('tok');
      vi.spyOn(publicApi, 'getBookingStatus').mockResolvedValue(status());
      vi.spyOn(publicApi, 'cancelBooking').mockRejectedValue(new Error('offline'));
      vi.spyOn(window, 'confirm').mockReturnValue(true);
      render(<PendingPaymentNotice />);

      fireEvent.click(await cancelButton());

      expect(await screen.findByText(/could not release the slot/i)).toBeInTheDocument();
      expect(readPendingBooking()).toBe('tok');
    });
  });

  it('says nothing if the booking cannot be checked', async () => {
    rememberPendingBooking('tok');
    vi.spyOn(publicApi, 'getBookingStatus').mockRejectedValue(new Error('offline'));
    const { container } = render(<PendingPaymentNotice />);
    await waitFor(() => expect(publicApi.getBookingStatus).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
