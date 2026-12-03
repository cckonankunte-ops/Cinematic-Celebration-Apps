import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import { ApiError } from '@/api/client';
import { MetaTrackingPage } from './MetaTrackingPage';
import { metaFormSchema } from './meta-schema';

// Render the page in isolation: no QueryClient and no live API.
const mutateAsync = vi.fn();
let settings: { data?: unknown; isLoading: boolean; isError: boolean };
vi.mock('./meta-queries', () => ({
  useMetaSettings: () => settings,
  useUpdateMetaSettings: () => ({ mutateAsync, isSuccess: false }),
}));

const OFF = { enabled: false, pixel_id: null, updated_at: null };
const ON = { enabled: true, pixel_id: '123456789012345', updated_at: '2026-12-01T10:00:00Z' };

function show(data: unknown): void {
  settings = { data, isLoading: false, isError: false };
}

describe('MetaTrackingPage', () => {
  beforeEach(() => {
    mutateAsync.mockReset().mockResolvedValue(ON);
    show(OFF);
  });

  it('says tracking is off when nothing is saved', () => {
    render(<MetaTrackingPage />);
    expect(screen.getByRole('status')).toHaveTextContent(/tracking is off/i);
    expect(screen.getByLabelText('Pixel ID')).toHaveValue('');
  });

  it('says tracking is on and shows the saved Pixel ID', () => {
    show(ON);
    render(<MetaTrackingPage />);
    expect(screen.getByRole('status')).toHaveTextContent(/tracking is on with pixel 123456789012345/i);
    expect(screen.getByLabelText('Pixel ID')).toHaveValue('123456789012345');
    expect(screen.getByLabelText(/turn tracking on/i)).toBeChecked();
  });

  it('saves the Pixel ID and the switch', async () => {
    render(<MetaTrackingPage />);

    fireEvent.change(screen.getByLabelText('Pixel ID'), { target: { value: ' 123456789012345 ' } });
    fireEvent.click(screen.getByLabelText(/turn tracking on/i));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync).toHaveBeenCalledWith({ enabled: true, pixel_id: '123456789012345' });
  });

  it('will not turn tracking on without a Pixel ID', async () => {
    render(<MetaTrackingPage />);

    fireEvent.click(screen.getByLabelText(/turn tracking on/i));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByText(/add the pixel id before turning tracking on/i)).toBeInTheDocument();
    expect(mutateAsync).not.toHaveBeenCalled();
  });

  it('will not accept letters in the Pixel ID', async () => {
    render(<MetaTrackingPage />);

    fireEvent.change(screen.getByLabelText('Pixel ID'), { target: { value: '12ab' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByText(/digits only/i)).toBeInTheDocument();
    expect(mutateAsync).not.toHaveBeenCalled();
  });

  it('shows the answer when the server refuses the change', async () => {
    mutateAsync.mockRejectedValue(new ApiError('VALIDATION_ERROR', 'Nope, not allowed.', 422));
    render(<MetaTrackingPage />);

    fireEvent.change(screen.getByLabelText('Pixel ID'), { target: { value: '123456789012345' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByText('Nope, not allowed.')).toBeInTheDocument();
  });

  it('has nothing to save until something changes', () => {
    render(<MetaTrackingPage />);
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('says so when the settings cannot be loaded', () => {
    settings = { data: undefined, isLoading: false, isError: true };
    render(<MetaTrackingPage />);
    expect(screen.getByText(/could not load/i)).toBeInTheDocument();
  });
});

describe('metaFormSchema', () => {
  it('lets tracking stay off with no Pixel ID', () => {
    expect(metaFormSchema.safeParse({ enabled: false, pixel_id: '' }).success).toBe(true);
  });
  it('allows a Pixel ID with tracking off', () => {
    expect(metaFormSchema.safeParse({ enabled: false, pixel_id: '123' }).success).toBe(true);
  });
  it.each(['abc', '12 34', '1'.repeat(33)])('rejects the Pixel ID %s', (pixel) => {
    expect(metaFormSchema.safeParse({ enabled: false, pixel_id: pixel }).success).toBe(false);
  });
});
