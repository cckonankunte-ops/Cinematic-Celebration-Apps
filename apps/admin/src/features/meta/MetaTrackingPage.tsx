/**
 * Meta ads tracking (admin-only): the on/off switch and the Pixel ID.
 *
 * When tracking is on, the customer site loads the Meta pixel and tells Meta about
 * visits, leads and paid bookings, so Meta can find more people like the ones who
 * book. Nothing on this page is secret.
 */

import { useEffect } from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';

import { ApiError } from '@/api/client';
import { formatDateTime } from '@/lib/dates';
import { metaFormSchema, type MetaFormValues } from './meta-schema';
import { useMetaSettings, useUpdateMetaSettings } from './meta-queries';

const inputClass =
  'w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-gray-500 focus:outline-none';

export function MetaTrackingPage(): JSX.Element {
  const settings = useMetaSettings();
  const update = useUpdateMetaSettings();
  const {
    register,
    handleSubmit,
    reset,
    setError,
    formState: { errors, isSubmitting, isDirty },
  } = useForm<MetaFormValues>({
    resolver: zodResolver(metaFormSchema),
    defaultValues: { enabled: false, pixel_id: '' },
  });

  // Fill the form once the saved settings arrive (and after every save).
  useEffect(() => {
    if (settings.data) {
      reset({ enabled: settings.data.enabled, pixel_id: settings.data.pixel_id ?? '' });
    }
  }, [settings.data, reset]);

  const onSubmit = async (values: MetaFormValues): Promise<void> => {
    try {
      await update.mutateAsync({ enabled: values.enabled, pixel_id: values.pixel_id });
    } catch (err) {
      const message = err instanceof ApiError ? err.message : 'Could not save the settings.';
      setError('root', { message });
    }
  };

  if (settings.isLoading) {
    return <p className="text-sm text-gray-500">Loading…</p>;
  }
  if (settings.isError || !settings.data) {
    return <p className="text-sm text-red-600">Could not load the Meta tracking settings.</p>;
  }

  const saved = settings.data;
  const live = saved.enabled && saved.pixel_id !== null;

  return (
    <section className="mx-auto max-w-2xl space-y-6">
      <header className="space-y-1">
        <h1 className="text-xl font-semibold text-gray-900">Meta ads tracking</h1>
        <p className="text-sm text-gray-600">
          Tell Meta which visitors become leads and which ones pay, so your ads can find more
          people like them. The site fires PageView, ViewContent (a plan was opened), Lead (a
          phone number or booking request was saved) and Purchase (the online advance was paid).
        </p>
      </header>

      <div
        role="status"
        className={`rounded border p-3 text-sm ${
          live
            ? 'border-green-200 bg-green-50 text-green-800'
            : 'border-gray-200 bg-gray-50 text-gray-700'
        }`}
      >
        {live
          ? `Tracking is ON with Pixel ${saved.pixel_id}.`
          : 'Tracking is OFF. Nothing is sent to Meta.'}
        {saved.updated_at && (
          <span className="block text-xs text-gray-500">
            Last changed {formatDateTime(saved.updated_at)}
          </span>
        )}
      </div>

      <form
        onSubmit={handleSubmit(onSubmit)}
        noValidate
        className="space-y-4 rounded-lg border border-gray-200 bg-white p-4"
      >
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1" {...register('enabled')} />
          <span>
            <span className="font-medium text-gray-900">Turn tracking on</span>
            <span className="block text-gray-600">
              The customer site loads the Meta pixel (within about a minute of saving).
            </span>
          </span>
        </label>

        <div className="space-y-1">
          <label htmlFor="pixel_id" className="block text-sm font-medium text-gray-700">
            Pixel ID
          </label>
          <input
            id="pixel_id"
            inputMode="numeric"
            autoComplete="off"
            placeholder="for example 123456789012345"
            className={inputClass}
            {...register('pixel_id')}
          />
          <p className="text-xs text-gray-500">
            In Meta Events Manager, open your pixel. The ID is the number shown under its name.
          </p>
          {errors.pixel_id && <p className="text-xs text-red-600">{errors.pixel_id.message}</p>}
        </div>

        {errors.root && <p className="text-sm text-red-600">{errors.root.message}</p>}
        {update.isSuccess && !isDirty && (
          <p className="text-sm text-green-700">Saved.</p>
        )}

        <button
          type="submit"
          disabled={isSubmitting || !isDirty}
          className="rounded bg-gray-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
        >
          {isSubmitting ? 'Saving…' : 'Save'}
        </button>
      </form>

      <section className="space-y-2 rounded-lg border border-gray-200 bg-white p-4 text-sm text-gray-700">
        <h2 className="font-semibold text-gray-900">Check that it works</h2>
        <ol className="list-decimal space-y-1 pl-5">
          <li>Install the free “Meta Pixel Helper” extension in Chrome.</li>
          <li>Open the customer site. The helper should show PageView for your pixel.</li>
          <li>
            In Meta Events Manager, open <em>Test events</em> and enter the site address to see
            events as they arrive.
          </li>
          <li>
            Then set up your ad with a Leads or Sales goal and choose Lead or Purchase as the
            conversion event.
          </li>
        </ol>
      </section>
    </section>
  );
}
