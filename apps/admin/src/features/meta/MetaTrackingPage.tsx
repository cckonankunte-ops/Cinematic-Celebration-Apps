/**
 * Meta ads tracking (admin-only): the browser pixel, and server events (Conversions
 * API) for Lead and Purchase.
 *
 * When tracking is on, the customer site loads the Meta pixel and tells Meta about
 * visits, leads and paid bookings, so Meta can find more people like the ones who
 * book. Server events send the same Lead and Purchase from the API as well, so
 * Meta still counts them when a browser blocks the pixel. The access token lives
 * only in the server's .env; this page shows only whether it is set.
 */

import { useEffect } from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';

import { ApiError } from '@/api/client';
import { formatDateTime } from '@/lib/dates';
import { metaFormSchema, type MetaFormValues } from './meta-schema';
import {
  useMetaEventSummary,
  useMetaSettings,
  useTestMetaConnection,
  useUpdateMetaSettings,
  type MetaSettings,
  type MetaSettingsUpdate,
} from './meta-queries';

const inputClass =
  'w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-gray-500 focus:outline-none';

function formValues(saved: MetaSettings): MetaFormValues {
  return {
    enabled: saved.enabled,
    pixel_id: saved.pixel_id ?? '',
    server_enabled: saved.server_enabled,
    test_event_code: saved.test_event_code ?? '',
  };
}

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
    defaultValues: { enabled: false, pixel_id: '', server_enabled: false, test_event_code: '' },
  });

  // Fill the form once the saved settings arrive (and after every save).
  useEffect(() => {
    if (settings.data) {
      reset(formValues(settings.data));
    }
  }, [settings.data, reset]);

  const onSubmit = async (values: MetaFormValues): Promise<void> => {
    const body: MetaSettingsUpdate = {
      enabled: values.enabled,
      pixel_id: values.pixel_id,
      test_event_code: values.test_event_code,
    };
    // Send the server switch only when it changed, so a save still works if the
    // token was later removed from the server.
    if (
      values.server_enabled !== undefined &&
      values.server_enabled !== settings.data?.server_enabled
    ) {
      body.server_enabled = values.server_enabled;
    }
    try {
      await update.mutateAsync(body);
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
          ? `Tracking is ON with Pixel ${saved.pixel_id}. Server events are ${
              saved.server_enabled && saved.token_configured ? 'ON' : 'OFF'
            }.`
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

        <fieldset className="space-y-4 border-t border-gray-200 pt-4">
          <legend className="sr-only">Server events</legend>
          <h2 className="text-sm font-semibold text-gray-900">Server events (Conversions API)</h2>
          <p
            className={`rounded border p-2 text-xs ${
              saved.token_configured
                ? 'border-green-200 bg-green-50 text-green-800'
                : 'border-amber-200 bg-amber-50 text-amber-800'
            }`}
          >
            {saved.token_configured
              ? 'Access token: set on the server.'
              : 'Access token: not set. Add META_CAPI_ACCESS_TOKEN to the server .env and restart the API.'}
          </p>

          <label className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-1"
              // Turning on needs the token; turning off is always allowed.
              disabled={!saved.token_configured && !saved.server_enabled}
              {...register('server_enabled')}
            />
            <span>
              <span className="font-medium text-gray-900">Send server events</span>
              <span className="block text-gray-600">
                The API also sends Lead and Purchase to Meta, with the same event IDs as the
                browser so Meta counts each one once. Phone and email are sent hashed.
              </span>
            </span>
          </label>
          {errors.server_enabled && (
            <p className="text-xs text-red-600">{errors.server_enabled.message}</p>
          )}

          <div className="space-y-1">
            <label htmlFor="test_event_code" className="block text-sm font-medium text-gray-700">
              Test Event Code
            </label>
            <input
              id="test_event_code"
              autoComplete="off"
              placeholder="for example TEST12345"
              className={inputClass}
              {...register('test_event_code')}
            />
            <p className="text-xs text-gray-500">
              From Events Manager → Test events. Server events then show there only. Clear it
              when you finish testing, or real events will not count.
            </p>
            {errors.test_event_code && (
              <p className="text-xs text-red-600">{errors.test_event_code.message}</p>
            )}
          </div>
        </fieldset>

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

      <ServerEventsPanel tokenConfigured={saved.token_configured} />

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

/** Test connection and the last 7 days of server events. */
function ServerEventsPanel({ tokenConfigured }: { tokenConfigured: boolean }): JSX.Element {
  const test = useTestMetaConnection();
  const summary = useMetaEventSummary();

  return (
    <section className="space-y-3 rounded-lg border border-gray-200 bg-white p-4 text-sm">
      <h2 className="font-semibold text-gray-900">Server events: last 7 days</h2>

      {summary.isLoading && <p className="text-gray-500">Loading…</p>}
      {summary.isError && <p className="text-red-600">Could not load the summary.</p>}
      {summary.data && (
        <>
          <dl className="grid grid-cols-3 gap-2 text-center">
            <div className="rounded bg-green-50 p-2">
              <dt className="text-xs text-gray-600">Sent</dt>
              <dd className="text-lg font-semibold text-green-800">{summary.data.sent}</dd>
            </div>
            <div className="rounded bg-gray-50 p-2">
              <dt className="text-xs text-gray-600">Waiting</dt>
              <dd className="text-lg font-semibold text-gray-800">{summary.data.waiting}</dd>
            </div>
            <div className="rounded bg-red-50 p-2">
              <dt className="text-xs text-gray-600">Failed</dt>
              <dd className="text-lg font-semibold text-red-800">{summary.data.failed}</dd>
            </div>
          </dl>
          <p className="text-xs text-gray-500">
            {summary.data.last_sent_at
              ? `Last sent ${formatDateTime(summary.data.last_sent_at)}.`
              : 'Nothing sent yet.'}
            {summary.data.last_failed_at &&
              ` Latest failed event queued ${formatDateTime(summary.data.last_failed_at)}.`}
          </p>
        </>
      )}

      <div className="space-y-2 border-t border-gray-200 pt-3">
        <button
          type="button"
          onClick={() => test.mutate()}
          disabled={!tokenConfigured || test.isPending}
          className="rounded border border-gray-300 px-4 py-2 text-sm font-medium text-gray-900 disabled:opacity-50"
        >
          {test.isPending ? 'Testing…' : 'Test connection'}
        </button>
        <p className="text-xs text-gray-500">
          Checks the token with Meta. No customer event is sent.
        </p>
        <div aria-live="polite">
          {test.data && (
            <p className={test.data.ok ? 'text-green-700' : 'text-red-600'}>
              {test.data.message}
            </p>
          )}
          {test.isError && <p className="text-red-600">Could not run the test. Try again.</p>}
        </div>
      </div>
    </section>
  );
}
