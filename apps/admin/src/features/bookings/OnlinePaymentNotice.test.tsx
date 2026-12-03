import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { OnlinePaymentNotice } from './OnlinePaymentNotice';

describe('OnlinePaymentNotice', () => {
  it('shows nothing for an ordinary manual booking', () => {
    const { container } = render(
      <OnlinePaymentNotice
        booking={{ payment_mode: 'manual', needs_refund: false, status: 'accepted' }}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('labels a booking paid online', () => {
    render(
      <OnlinePaymentNotice
        booking={{ payment_mode: 'gateway', needs_refund: false, status: 'accepted' }}
      />,
    );
    expect(screen.getByText('Paid online')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('warns when money sits on a booking that cannot keep it', () => {
    render(
      <OnlinePaymentNotice
        booking={{ payment_mode: 'gateway', needs_refund: true, status: 'expired' }}
      />,
    );
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(/needs a refund/i);
    expect(alert).toHaveTextContent(/expired/);
    expect(alert).toHaveTextContent(/void the payment/i);
  });
});
