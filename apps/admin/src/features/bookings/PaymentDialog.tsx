/**
 * Modal form to record a received payment against a booking. The amount is
 * entered in rupees and converted to integer paise via `rupeesToPaise` before
 * posting. On success the dialog invalidates queries (through the mutation
 * hook) and closes.
 */

import type { ChangeEvent } from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';

import { ApiError } from '@/api/client';
import { rupeesToPaise } from '@/lib/money';
import {
  DEFAULT_CHANNEL,
  MANUAL_CHANNELS,
  methodForChannel,
  methodOptionsForChannel,
  type PaymentMethodValue,
} from '@/lib/payment-channels';
import { useRecordPayment } from './booking-queries';
import { paymentFormSchema, type PaymentFormValues } from './booking-schema';

const METHOD_LABELS: Record<PaymentMethodValue, string> = {
  cash: 'Cash',
  upi: 'UPI',
  card: 'Card',
  other: 'Other',
};

interface PaymentDialogProps {
  bookingId: number;
  open: boolean;
  onClose: () => void;
}

export function PaymentDialog({
  bookingId,
  open,
  onClose,
}: PaymentDialogProps): JSX.Element | null {
  const recordPayment = useRecordPayment(bookingId);
  const {
    register,
    handleSubmit,
    reset,
    setError,
    setValue,
    watch,
    formState: { errors, isSubmitting },
  } = useForm<PaymentFormValues>({
    resolver: zodResolver(paymentFormSchema),
    // Shop QR is the most common way money is received, so it is preselected.
    defaultValues: { method: 'upi', channel: DEFAULT_CHANNEL },
  });

  const methodOptions = methodOptionsForChannel(watch('channel'));

  if (!open) {
    return null;
  }

  const onSubmit = handleSubmit(async (values) => {
    try {
      await recordPayment.mutateAsync({
        method: values.method,
        channel: values.channel,
        amount_paise: rupeesToPaise(values.amount_rupees),
        note: values.note,
      });
      reset();
      onClose();
    } catch (err) {
      const message = err instanceof ApiError ? err.message : 'Failed to record payment.';
      setError('root', { message });
    }
  });

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Record payment"
    >
      <form
        onSubmit={onSubmit}
        className="w-full max-w-sm space-y-4 rounded-lg bg-white p-5 shadow-lg"
      >
        <h2 className="text-base font-semibold text-gray-900">Record payment</h2>

        <div className="space-y-1">
          <label htmlFor="channel" className="block text-sm font-medium text-gray-700">
            Received via
          </label>
          <select
            id="channel"
            className="w-full rounded border border-gray-300 px-3 py-2 text-sm"
            {...register('channel', {
              // Preset the usual method for the channel; it can still be changed.
              onChange: (event: ChangeEvent<HTMLSelectElement>) => {
                const method = methodForChannel(event.target.value);
                if (method) {
                  setValue('method', method);
                }
              },
            })}
          >
            {MANUAL_CHANNELS.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
          {errors.channel && <p className="text-xs text-red-600">{errors.channel.message}</p>}
        </div>

        {/* The method follows the channel (Cash is cash, Shop QR is UPI...), so it
            is only asked where it genuinely varies: a POS machine or "Other". */}
        {methodOptions && (
          <div className="space-y-1">
            <label htmlFor="method" className="block text-sm font-medium text-gray-700">
              Method
            </label>
            <select
              id="method"
              className="w-full rounded border border-gray-300 px-3 py-2 text-sm"
              {...register('method')}
            >
              {methodOptions.map((m) => (
                <option key={m} value={m}>
                  {METHOD_LABELS[m]}
                </option>
              ))}
            </select>
          </div>
        )}

        <div className="space-y-1">
          <label htmlFor="amount" className="block text-sm font-medium text-gray-700">
            Amount (₹)
          </label>
          <input
            id="amount"
            type="number"
            step="0.01"
            min="0"
            className="w-full rounded border border-gray-300 px-3 py-2 text-sm"
            {...register('amount_rupees', { valueAsNumber: true })}
          />
          {errors.amount_rupees && (
            <p className="text-xs text-red-600">{errors.amount_rupees.message}</p>
          )}
        </div>

        <div className="space-y-1">
          <label htmlFor="note" className="block text-sm font-medium text-gray-700">
            Note (optional)
          </label>
          <input
            id="note"
            type="text"
            className="w-full rounded border border-gray-300 px-3 py-2 text-sm"
            {...register('note')}
          />
        </div>

        {errors.root && <p className="text-sm text-red-600">{errors.root.message}</p>}

        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-100"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={isSubmitting}
            className="rounded bg-gray-900 px-3 py-2 text-sm font-medium text-white hover:bg-gray-800 disabled:opacity-60"
          >
            {isSubmitting ? 'Saving…' : 'Save payment'}
          </button>
        </div>
      </form>
    </div>
  );
}
