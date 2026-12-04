/**
 * TanStack Query hooks for Meta ads tracking (admin-only).
 * Nothing here is secret: the access token lives only in the server's .env, and the
 * API says only whether it is set.
 */

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseMutationResult,
  type UseQueryResult,
} from '@tanstack/react-query';

import { api } from '@/api/client';

/** Mirrors the API `MetaSettingsRead`. */
export interface MetaSettings {
  enabled: boolean;
  pixel_id: string | null;
  server_enabled: boolean;
  test_event_code: string | null;
  /** Whether META_CAPI_ACCESS_TOKEN is set on the server (never its value). */
  token_configured: boolean;
  updated_at: string | null;
}

/** PATCH body: every field optional. An empty string clears `pixel_id` / `test_event_code`. */
export interface MetaSettingsUpdate {
  enabled?: boolean;
  pixel_id?: string;
  server_enabled?: boolean;
  test_event_code?: string;
}

/** Mirrors the API `MetaConnectionResult`. */
export interface MetaConnectionResult {
  ok: boolean;
  message: string;
}

/** Mirrors the API `MetaEventSummary` (last 7 days). */
export interface MetaEventSummary {
  sent: number;
  waiting: number;
  failed: number;
  last_sent_at: string | null;
  last_failed_at: string | null;
}

const KEY = ['meta-tracking', 'settings'] as const;
const SUMMARY_KEY = ['meta-tracking', 'summary'] as const;
const BASE = '/api/v1/admin/meta-tracking';

export function useMetaSettings(): UseQueryResult<MetaSettings> {
  return useQuery<MetaSettings>({
    queryKey: KEY,
    queryFn: () => api.get<MetaSettings>(`${BASE}/settings`),
  });
}

export function useUpdateMetaSettings(): UseMutationResult<
  MetaSettings,
  unknown,
  MetaSettingsUpdate
> {
  const qc = useQueryClient();
  return useMutation<MetaSettings, unknown, MetaSettingsUpdate>({
    mutationFn: (body) => api.patch<MetaSettings>(`${BASE}/settings`, body),
    onSuccess: (saved) => {
      qc.setQueryData(KEY, saved);
    },
  });
}

export function useTestMetaConnection(): UseMutationResult<MetaConnectionResult, unknown, void> {
  return useMutation<MetaConnectionResult, unknown, void>({
    mutationFn: () => api.post<MetaConnectionResult>(`${BASE}/test-connection`),
  });
}

export function useMetaEventSummary(): UseQueryResult<MetaEventSummary> {
  return useQuery<MetaEventSummary>({
    queryKey: SUMMARY_KEY,
    queryFn: () => api.get<MetaEventSummary>(`${BASE}/summary`),
    refetchInterval: 60_000,
  });
}
