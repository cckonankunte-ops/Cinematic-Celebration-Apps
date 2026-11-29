/**
 * Payment history: every individual payment received in the chosen range, one
 * row each, oldest first, with the date and time it was recorded. A reversal (a
 * void) is its own negative row and the payment it voided is labelled, so the
 * list always adds up to the ledger. The summary covers the whole range, not
 * just the pages loaded so far.
 */

import { Link } from 'react-router-dom';

import { formatDateTime } from '@/lib/dates';
import { formatRupees } from '@/lib/money';
import { channelLabel, FILTER_CHANNELS } from '@/lib/payment-channels';
import { methodLabel } from './methods';
import { SummaryCards } from './SummaryCards';
import type { PaymentHistoryResult, PaymentHistoryRow } from './types';

interface PaymentHistoryTableProps {
  /** Pages loaded so far; the summary is read from the last one. */
  pages: PaymentHistoryResult[];
  hasMore: boolean;
  isLoadingMore: boolean;
  onLoadMore: () => void;
}

function StatusBadge({ row }: { row: PaymentHistoryRow }): JSX.Element | null {
  if (row.is_reversal) {
    return (
      <span className="rounded bg-red-100 px-1.5 py-0.5 text-xs font-medium text-red-700">
        Reversal
      </span>
    );
  }
  if (row.is_voided) {
    return (
      <span className="rounded bg-gray-200 px-1.5 py-0.5 text-xs font-medium text-gray-700">
        Voided
      </span>
    );
  }
  return null;
}

function amountClass(row: PaymentHistoryRow): string {
  return row.amount_paise < 0 ? 'font-medium text-red-600' : 'font-medium text-gray-900';
}

export function PaymentHistoryTable({
  pages,
  hasMore,
  isLoadingMore,
  onLoadMore,
}: PaymentHistoryTableProps): JSX.Element {
  const rows = pages.flatMap((p) => p.rows);
  const last = pages[pages.length - 1];
  const summary = last.summary;

  // One card per channel that has payments, in the same order as the filter chips.
  const channelCards = FILTER_CHANNELS.filter((c) => c in summary.by_channel).map((c) => ({
    label: channelLabel(c === 'unspecified' ? null : c),
    value: formatRupees(summary.by_channel[c]),
  }));

  return (
    <div className="space-y-3">
      <SummaryCards
        cards={[
          { label: 'Total received', value: formatRupees(summary.total_paise), tone: 'good' },
          { label: 'Payments', value: String(summary.payment_count) },
          ...channelCards,
        ]}
      />

      {rows.length === 0 && (
        <p className="py-6 text-center text-sm text-gray-500">
          No payments received in this range.
        </p>
      )}

      {/* Phone: one card per payment. */}
      <ul className="space-y-2 md:hidden">
        {rows.map((row) => (
          <li
            key={row.id}
            className="space-y-1 rounded border border-gray-200 bg-white p-3 text-sm"
          >
            <div className="flex items-start justify-between gap-2">
              <span className="text-xs text-gray-500">{formatDateTime(row.received_at)}</span>
              <span className={amountClass(row)}>{formatRupees(row.amount_paise)}</span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Link
                to={`/bookings/${row.booking_id}/edit`}
                className="font-mono text-xs text-blue-700 underline"
              >
                {row.booking_reference}
              </Link>
              <span className="text-gray-900">{row.booking_name}</span>
              <StatusBadge row={row} />
            </div>
            <p className="text-xs text-gray-600">
              {channelLabel(row.channel)} · {methodLabel(row.method)} · by {row.recorded_by}
            </p>
            {(row.provider_ref || row.note) && (
              <p className="text-xs text-gray-500">
                {[row.provider_ref, row.note].filter(Boolean).join(' · ')}
              </p>
            )}
          </li>
        ))}
      </ul>

      {/* Desktop: a table. */}
      {rows.length > 0 && (
        <div className="hidden overflow-x-auto md:block">
          <table className="w-full border-collapse text-sm">
            <thead>
              <tr className="border-b border-gray-200 text-left text-gray-500">
                <th className="py-2 pr-4">Date and time</th>
                <th className="py-2 pr-4">Booking</th>
                <th className="py-2 pr-4">Customer</th>
                <th className="py-2 pr-4">Channel</th>
                <th className="py-2 pr-4">Method</th>
                <th className="py-2 pr-4 text-right">Amount</th>
                <th className="py-2 pr-4">Recorded by</th>
                <th className="py-2 pr-4">Reference / note</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id} className="border-b border-gray-100 align-top">
                  <td className="whitespace-nowrap py-2 pr-4">
                    {formatDateTime(row.received_at)}
                  </td>
                  <td className="py-2 pr-4">
                    <Link
                      to={`/bookings/${row.booking_id}/edit`}
                      className="font-mono text-xs text-blue-700 underline"
                    >
                      {row.booking_reference}
                    </Link>
                  </td>
                  <td className="py-2 pr-4">{row.booking_name}</td>
                  <td className="py-2 pr-4">{channelLabel(row.channel)}</td>
                  <td className="py-2 pr-4">{methodLabel(row.method)}</td>
                  <td className={`py-2 pr-4 text-right ${amountClass(row)}`}>
                    {formatRupees(row.amount_paise)}
                  </td>
                  <td className="py-2 pr-4">{row.recorded_by}</td>
                  <td className="py-2 pr-4 text-gray-600">
                    <StatusBadge row={row} />{' '}
                    {[row.provider_ref, row.note].filter(Boolean).join(' · ')}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-gray-600">
        <span>
          Showing {rows.length} of {last.total_rows}
        </span>
        {hasMore && (
          <button
            type="button"
            onClick={onLoadMore}
            disabled={isLoadingMore}
            className="rounded border border-gray-300 px-3 py-1.5 font-medium text-gray-700 hover:bg-gray-50 disabled:opacity-60"
          >
            {isLoadingMore ? 'Loading…' : 'Load more'}
          </button>
        )}
      </div>
    </div>
  );
}
