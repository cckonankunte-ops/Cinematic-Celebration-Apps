/**
 * TanStack Query hooks for the Meta ads tracking settings (admin-only).
 * Nothing here is secret: just the on/off switch and the public Pixel ID.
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
  updated_at: string | null;
}

/** PATCH body: every field optional. An empty `pixel_id` clears it. */
export interface MetaSettingsUpdate {
  enabled?: boolean;
  pixel_id?: string;
}

const KEY = ['meta-tracking', 'settings'] as const;
const PATH = '/api/v1/admin/meta-tracking/settings';

export function useMetaSettings(): UseQueryResult<MetaSettings> {
  return useQuery<MetaSettings>({
    queryKey: KEY,
    queryFn: () => api.get<MetaSettings>(PATH),
  });
}

export function useUpdateMetaSettings(): UseMutationResult<
  MetaSettings,
  unknown,
  MetaSettingsUpdate
> {
  const qc = useQueryClient();
  return useMutation<MetaSettings, unknown, MetaSettingsUpdate>({
    mutationFn: (body) => api.patch<MetaSettings>(PATH, body),
    onSuccess: (saved) => {
      qc.setQueryData(KEY, saved);
    },
  });
}
