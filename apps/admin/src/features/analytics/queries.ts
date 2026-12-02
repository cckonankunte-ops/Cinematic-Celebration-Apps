/**
 * TanStack Query hooks for the admin-only analytics reports. Each report is
 * keyed by name + location + filters, runs only for the active tab, and is
 * disabled until a location is selected. The endpoints themselves require the
 * `admin` role server-side.
 */

import {
  useInfiniteQuery,
  useQuery,
  type UseInfiniteQueryResult,
  type InfiniteData,
  type UseQueryResult,
} from '@tanstack/react-query';

import { api } from '@/api/client';
import type {
  AnalyticsFilters,
  CreatedBookingsResult,
  PaymentHistoryResult,
  SlotAmountsResult,
  TodayIncomeResult,
} from './types';

/** Query string for a report: location, inclusive date range, repeated status. */
export function buildAnalyticsQuery(
  locationId: number,
  filters: AnalyticsFilters,
): URLSearchParams {
  const params = new URLSearchParams({
    location_id: String(locationId),
    date_from: filters.dateFrom,
    date_to: filters.dateTo,
  });
  for (const status of filters.statuses) {
    params.append('status', status);
  }
  for (const channel of filters.channels ?? []) {
    params.append('channel', channel);
  }
  return params;
}

/** Rows fetched per request on the Payment history tab. */
export const PAYMENT_HISTORY_PAGE_SIZE = 200;

/**
 * Payment history, paged with a "Load more" button. The summary comes back on
 * every page and always covers the whole filtered range.
 */
export function usePaymentHistory(
  locationId: number | null,
  filters: AnalyticsFilters,
  enabled = true,
): UseInfiniteQueryResult<InfiniteData<PaymentHistoryResult>> {
  const valid =
    filters.dateFrom !== '' && filters.dateTo !== '' && filters.dateTo >= filters.dateFrom;
  return useInfiniteQuery<
    PaymentHistoryResult,
    Error,
    InfiniteData<PaymentHistoryResult>,
    unknown[],
    number
  >({
    queryKey: ['analytics', 'payment-history', locationId, filters],
    initialPageParam: 0,
    queryFn: ({ pageParam }) => {
      const params = buildAnalyticsQuery(locationId as number, filters);
      params.set('limit', String(PAYMENT_HISTORY_PAGE_SIZE));
      params.set('offset', String(pageParam));
      return api.get<PaymentHistoryResult>(
        `/api/v1/admin/analytics/payment-history?${params.toString()}`,
      );
    },
    getNextPageParam: (last) => (last.has_more ? last.offset + last.rows.length : undefined),
    enabled: enabled && locationId !== null && valid,
  });
}

function useReport<T>(
  name: string,
  locationId: number | null,
  filters: AnalyticsFilters,
  enabled: boolean,
  requireStatus: boolean,
): UseQueryResult<T> {
  // An empty status list on a booking report would silently fall back to the
  // server default (accepted), so don't query until one is chosen.
  const valid =
    filters.dateFrom !== '' &&
    filters.dateTo !== '' &&
    filters.dateTo >= filters.dateFrom &&
    (!requireStatus || filters.statuses.length > 0);
  return useQuery<T>({
    queryKey: ['analytics', name, locationId, filters],
    queryFn: () =>
      api.get<T>(
        `/api/v1/admin/analytics/${name}?${buildAnalyticsQuery(
          locationId as number,
          filters,
        ).toString()}`,
      ),
    enabled: enabled && locationId !== null && valid,
  });
}

export function useSlotAmounts(
  locationId: number | null,
  filters: AnalyticsFilters,
  enabled = true,
): UseQueryResult<SlotAmountsResult> {
  return useReport<SlotAmountsResult>('slot-amounts', locationId, filters, enabled, true);
}

export function useCreatedBookings(
  locationId: number | null,
  filters: AnalyticsFilters,
  enabled = true,
): UseQueryResult<CreatedBookingsResult> {
  return useReport<CreatedBookingsResult>(
    'created-bookings',
    locationId,
    filters,
    enabled,
    true,
  );
}

export function useTodayIncome(
  locationId: number | null,
  filters: AnalyticsFilters,
  enabled = true,
): UseQueryResult<TodayIncomeResult> {
  return useReport<TodayIncomeResult>('today-income', locationId, filters, enabled, false);
}
