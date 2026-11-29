import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

import { PaymentDialog } from './PaymentDialog';

// Mock the mutation hook so the dialog can be rendered in isolation without a
// QueryClient or a live API. `mutateAsync` records the body it was called with.
const mutateAsync = vi.fn().mockResolvedValue({ id: 1 });
vi.mock('./booking-queries', () => ({
  useRecordPayment: () => ({ mutateAsync, isPending: false }),
}));

describe('PaymentDialog', () => {
  beforeEach(() => {
    mutateAsync.mockClear();
  });

  it('renders nothing when closed', () => {
    const { container } = render(
      <PaymentDialog bookingId={1} open={false} onClose={() => {}} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('renders the form fields when open', () => {
    render(<PaymentDialog bookingId={1} open onClose={() => {}} />);
    expect(screen.getByText('Record payment')).toBeInTheDocument();
    expect(screen.getByLabelText('Method')).toBeInTheDocument();
    expect(screen.getByLabelText('Amount (₹)')).toBeInTheDocument();
  });

  it('converts rupees to paise and records the payment on submit', async () => {
    const onClose = vi.fn();
    render(<PaymentDialog bookingId={9} open onClose={onClose} />);

    fireEvent.change(screen.getByLabelText('Amount (₹)'), { target: { value: '500' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save payment' }));

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({ method: 'upi', amount_paise: 50000 }),
    );
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('defaults the channel to Shop QR and sends it', async () => {
    render(<PaymentDialog bookingId={9} open onClose={() => {}} />);

    expect(screen.getByLabelText('Received via')).toHaveValue('shop_qr');
    fireEvent.change(screen.getByLabelText('Amount (₹)'), { target: { value: '500' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save payment' }));

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({ channel: 'shop_qr', method: 'upi' }),
    );
  });

  it('presets the method when the channel changes, and it can still be changed', async () => {
    render(<PaymentDialog bookingId={9} open onClose={() => {}} />);

    fireEvent.change(screen.getByLabelText('Received via'), { target: { value: 'pos' } });
    expect(screen.getByLabelText('Method')).toHaveValue('card');

    fireEvent.change(screen.getByLabelText('Received via'), { target: { value: 'cash' } });
    expect(screen.getByLabelText('Method')).toHaveValue('cash');

    // POS can take UPI too, so the method may be changed by hand.
    fireEvent.change(screen.getByLabelText('Received via'), { target: { value: 'pos' } });
    fireEvent.change(screen.getByLabelText('Method'), { target: { value: 'upi' } });
    fireEvent.change(screen.getByLabelText('Amount (₹)'), { target: { value: '100' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save payment' }));

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({ channel: 'pos', method: 'upi' }),
    );
  });

  it('does not offer the Cashfree channel', () => {
    render(<PaymentDialog bookingId={9} open onClose={() => {}} />);
    const values = Array.from(
      (screen.getByLabelText('Received via') as HTMLSelectElement).options,
    ).map((o) => o.value);
    expect(values).toEqual(['cash', 'shop_qr', 'pos', 'advance_qr', 'other']);
  });

  it('blocks a mismatched cash pairing', async () => {
    render(<PaymentDialog bookingId={9} open onClose={() => {}} />);

    fireEvent.change(screen.getByLabelText('Received via'), { target: { value: 'cash' } });
    fireEvent.change(screen.getByLabelText('Method'), { target: { value: 'upi' } });
    fireEvent.change(screen.getByLabelText('Amount (₹)'), { target: { value: '100' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save payment' }));

    expect(
      await screen.findByText('Cash method and Cash channel go together.'),
    ).toBeInTheDocument();
    expect(mutateAsync).not.toHaveBeenCalled();
  });

  it('does not submit when the amount is empty', async () => {
    render(<PaymentDialog bookingId={1} open onClose={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: 'Save payment' }));
    await waitFor(() => expect(mutateAsync).not.toHaveBeenCalled());
  });
});
