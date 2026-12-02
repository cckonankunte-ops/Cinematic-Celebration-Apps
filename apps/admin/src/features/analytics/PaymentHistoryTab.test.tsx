import type { ComponentProps } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

import { AnalyticsPage } from './AnalyticsPage';
import { PaymentHistoryTable } from './PaymentHistoryTable';
import type { AnalyticsFilters, PaymentHistoryResult, PaymentHistoryRow } from './types';

function row(overrides: Partial<PaymentHistoryRow>): PaymentHistoryRow {
  return {
    id: 1,
    received_at: '2099-11-21T06:00:00Z',
    booking_id: 7,
    booking_reference: 'CC-ABC123',
    booking_name: 'Asha',
    channel: 'shop_qr',
    method: 'upi',
    amount_paise: 50000,
    recorded_by: 'reception1',
    provider_ref: null,
    note: null,
    is_reversal: false,
    is_voided: false,
    ...overrides,
  };
}

function page(rows: PaymentHistoryRow[], extra: Partial<PaymentHistoryResult> = {}) {
  const result: PaymentHistoryResult = {
    rows,
    summary: {
      total_paise: 150000,
      payment_count: 5,
      by_channel: { shop_qr: 50000, pos: 100000, unspecified: 0 },
    },
    total_rows: 5,
    limit: 200,
    offset: 0,
    has_more: false,
    ...extra,
  };
  return result;
}

function renderTable(props: Partial<ComponentProps<typeof PaymentHistoryTable>> = {}) {
  return render(
    <MemoryRouter>
      <PaymentHistoryTable
        pages={[page([row({})])]}
        hasMore={false}
        isLoadingMore={false}
        onLoadMore={() => {}}
        {...props}
      />
    </MemoryRouter>,
  );
}

describe('PaymentHistoryTable', () => {
  it('shows the total, the payment count and one card per channel', () => {
    renderTable();
    expect(screen.getByText('Total received')).toBeInTheDocument();
    expect(screen.getByText('Payments')).toBeInTheDocument();
    // Shop QR is also the channel of the row, so it appears more than once.
    expect(screen.getAllByText('Shop QR').length).toBeGreaterThan(0);
    expect(screen.getByText('POS machine')).toBeInTheDocument();
    expect(screen.getByText('Not specified')).toBeInTheDocument();
    expect(screen.queryByText('Cashfree online')).not.toBeInTheDocument();
  });

  it('shows each payment with the date and time it was recorded', () => {
    renderTable();
    // 06:00 UTC is 11:30 AM in IST. The phone and desktop layouts both render.
    expect(screen.getAllByText(/21 Nov/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/11:30/).length).toBeGreaterThan(0);
    expect(screen.getAllByText('CC-ABC123')[0]).toHaveAttribute('href', '/bookings/7/edit');
    expect(screen.getAllByText('reception1').length).toBeGreaterThan(0);
  });

  it('labels reversals and voided payments and shows negatives in red', () => {
    renderTable({
      pages: [
        page([
          row({ id: 1, is_voided: true }),
          row({ id: 2, amount_paise: -50000, is_reversal: true, note: 'wrong amount' }),
        ]),
      ],
    });
    expect(screen.getAllByText('Voided').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Reversal').length).toBeGreaterThan(0);
    const negative = screen.getAllByText(/50,?000|500/).find((el) =>
      el.className.includes('text-red-600'),
    );
    expect(negative).toBeDefined();
  });

  it('shows the not-specified label for older payments', () => {
    renderTable({ pages: [page([row({ channel: null })])] });
    expect(screen.getAllByText(/Not specified/).length).toBeGreaterThan(1);
  });

  it('shows the paging line and a Load more button only when there is more', () => {
    const onLoadMore = vi.fn();
    const { rerender } = renderTable({
      pages: [page([row({ id: 1 }), row({ id: 2 })], { has_more: true })],
      hasMore: true,
      onLoadMore,
    });
    expect(screen.getByText('Showing 2 of 5')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    expect(onLoadMore).toHaveBeenCalledTimes(1);

    rerender(
      <MemoryRouter>
        <PaymentHistoryTable
          pages={[page([row({ id: 1 })], { total_rows: 1 })]}
          hasMore={false}
          isLoadingMore={false}
          onLoadMore={onLoadMore}
        />
      </MemoryRouter>,
    );
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
  });

  it('combines the pages loaded so far and reads totals from the last page', () => {
    renderTable({
      pages: [
        page([row({ id: 1 })], { has_more: true }),
        page([row({ id: 2, booking_name: 'Meera' })], { offset: 1 }),
      ],
    });
    expect(screen.getByText('Showing 2 of 5')).toBeInTheDocument();
    expect(screen.getAllByText('Meera').length).toBeGreaterThan(0);
  });

  it('says so when there are no payments', () => {
    renderTable({
      pages: [
        page([], {
          total_rows: 0,
          summary: { total_paise: 0, payment_count: 0, by_channel: {} },
        }),
      ],
    });
    expect(screen.getByText('No payments received in this range.')).toBeInTheDocument();
  });
});

// --- The tab on the Analytics page ------------------------------------------
const usePaymentHistoryMock = vi.fn();

vi.mock('./queries', async () => {
  const actual = await vi.importActual<typeof import('./queries')>('./queries');
  const idle = { data: undefined, isLoading: false, isError: false };
  return {
    ...actual,
    useSlotAmounts: () => idle,
    useCreatedBookings: () => idle,
    useTodayIncome: () => idle,
    usePaymentHistory: (...args: unknown[]) => usePaymentHistoryMock(...args),
  };
});
vi.mock('@/features/auth/useAuth', () => ({
  useAuth: () => ({ user: { role: 'admin' } }),
}));
vi.mock('@/features/location/useLocation', () => ({
  useLocation: () => ({
    locations: [{ id: 1, name: 'Hulimavu' }],
    selectedLocationId: 1,
    canSwitch: false,
    selectLocation: () => {},
  }),
}));

describe('Analytics Payment history tab', () => {
  beforeEach(() => {
    usePaymentHistoryMock.mockReset();
    usePaymentHistoryMock.mockReturnValue({
      data: { pages: [page([row({})])] },
      isLoading: false,
      isError: false,
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage: vi.fn(),
    });
  });

  const renderPage = () =>
    render(
      <MemoryRouter>
        <AnalyticsPage />
      </MemoryRouter>,
    );

  it('adds a Payment history tab that shows channel chips instead of status chips', () => {
    renderPage();
    expect(screen.getByRole('group', { name: 'Booking status' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Payment history' }));

    expect(screen.queryByRole('group', { name: 'Booking status' })).not.toBeInTheDocument();
    const group = screen.getByRole('group', { name: 'Channel' });
    expect(group).toBeInTheDocument();
    expect(screen.getByText('All channels')).toBeInTheDocument();
    expect(screen.getByText('Total received')).toBeInTheDocument();
  });

  it('sends the chosen channels to the report', () => {
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Payment history' }));

    fireEvent.click(screen.getByRole('button', { name: 'POS machine' }));
    fireEvent.click(screen.getByRole('button', { name: 'Not specified' }));

    const calls = usePaymentHistoryMock.mock.calls;
    const [locationId, filters] = calls[calls.length - 1] as [number, AnalyticsFilters];
    expect(locationId).toBe(1);
    expect(filters.channels).toEqual(['pos', 'unspecified']);
    expect(screen.queryByText('All channels')).not.toBeInTheDocument();
  });
});
