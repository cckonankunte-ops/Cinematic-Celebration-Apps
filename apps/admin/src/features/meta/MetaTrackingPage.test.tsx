import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import { ApiError } from '@/api/client';
import { MetaTrackingPage } from './MetaTrackingPage';
import { metaFormSchema } from './meta-schema';

// Render the page in isolation: no QueryClient and no live API.
const mutateAsync = vi.fn();
const testMutate = vi.fn();
let settings: { data?: unknown; isLoading: boolean; isError: boolean };
let testState: { data?: { ok: boolean; message: string }; isPending: boolean; isError: boolean };
let summary: { data?: unknown; isLoading: boolean; isError: boolean };
vi.mock('./meta-queries', () => ({
  useMetaSettings: () => settings,
  useUpdateMetaSettings: () => ({ mutateAsync, isSuccess: false }),
  useTestMetaConnection: () => ({ mutate: testMutate, ...testState }),
  useMetaEventSummary: () => summary,
}));

const SERVER_OFF = { server_enabled: false, test_event_code: null, token_configured: false };
const OFF = { enabled: false, pixel_id: null, updated_at: null, ...SERVER_OFF };
const ON = {
  enabled: true,
  pixel_id: '123456789012345',
  updated_at: '2026-12-01T10:00:00Z',
  ...SERVER_OFF,
};
const ON_WITH_TOKEN = { ...ON, token_configured: true };
const EMPTY_SUMMARY = {
  sent: 0,
  waiting: 0,
  failed: 0,
  last_sent_at: null,
  last_failed_at: null,
};

function show(data: unknown): void {
  settings = { data, isLoading: false, isError: false };
}

const serverSwitch = (): HTMLElement => screen.getByLabelText(/send server events/i);
const saveButton = (): HTMLElement => screen.getByRole('button', { name: 'Save' });

describe('MetaTrackingPage', () => {
  beforeEach(() => {
    mutateAsync.mockReset().mockResolvedValue(ON);
    testMutate.mockReset();
    testState = { isPending: false, isError: false };
    summary = { data: EMPTY_SUMMARY, isLoading: false, isError: false };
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
    expect(screen.getByRole('status')).toHaveTextContent(/server events are off/i);
    expect(screen.getByLabelText('Pixel ID')).toHaveValue('123456789012345');
    expect(screen.getByLabelText(/turn tracking on/i)).toBeChecked();
  });

  it('saves the Pixel ID and the switch', async () => {
    render(<MetaTrackingPage />);

    fireEvent.change(screen.getByLabelText('Pixel ID'), { target: { value: ' 123456789012345 ' } });
    fireEvent.click(screen.getByLabelText(/turn tracking on/i));
    fireEvent.click(saveButton());

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync).toHaveBeenCalledWith({
      enabled: true,
      pixel_id: '123456789012345',
      test_event_code: '',
    });
  });

  it('will not turn tracking on without a Pixel ID', async () => {
    render(<MetaTrackingPage />);

    fireEvent.click(screen.getByLabelText(/turn tracking on/i));
    fireEvent.click(saveButton());

    expect(await screen.findByText(/add the pixel id before turning tracking on/i)).toBeInTheDocument();
    expect(mutateAsync).not.toHaveBeenCalled();
  });

  it('will not accept letters in the Pixel ID', async () => {
    render(<MetaTrackingPage />);

    fireEvent.change(screen.getByLabelText('Pixel ID'), { target: { value: '12ab' } });
    fireEvent.click(saveButton());

    expect(await screen.findByText(/digits only/i)).toBeInTheDocument();
    expect(mutateAsync).not.toHaveBeenCalled();
  });

  it('shows the answer when the server refuses the change', async () => {
    mutateAsync.mockRejectedValue(new ApiError('VALIDATION_ERROR', 'Nope, not allowed.', 422));
    render(<MetaTrackingPage />);

    fireEvent.change(screen.getByLabelText('Pixel ID'), { target: { value: '123456789012345' } });
    fireEvent.click(saveButton());

    expect(await screen.findByText('Nope, not allowed.')).toBeInTheDocument();
  });

  it('has nothing to save until something changes', () => {
    render(<MetaTrackingPage />);
    expect(saveButton()).toBeDisabled();
  });

  it('says so when the settings cannot be loaded', () => {
    settings = { data: undefined, isLoading: false, isError: true };
    render(<MetaTrackingPage />);
    expect(screen.getByText(/could not load the meta tracking settings/i)).toBeInTheDocument();
  });

  // --- server events ----------------------------------------------------------------
  it('without a token, says so and keeps the server switch and test button disabled', () => {
    show(ON);
    render(<MetaTrackingPage />);

    expect(screen.getByText(/access token: not set/i)).toBeInTheDocument();
    expect(serverSwitch()).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled();
  });

  it('with a token, turns server events on', async () => {
    show(ON_WITH_TOKEN);
    render(<MetaTrackingPage />);

    expect(screen.getByText(/access token: set on the server/i)).toBeInTheDocument();
    fireEvent.click(serverSwitch());
    fireEvent.click(saveButton());

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync).toHaveBeenCalledWith(expect.objectContaining({ server_enabled: true }));
  });

  it('does not resend an unchanged server switch', async () => {
    show({ ...ON_WITH_TOKEN, server_enabled: true });
    render(<MetaTrackingPage />);

    fireEvent.change(screen.getByLabelText('Test Event Code'), { target: { value: 'TEST1' } });
    fireEvent.click(saveButton());

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync.mock.calls[0][0]).not.toHaveProperty('server_enabled');
    expect(mutateAsync.mock.calls[0][0]).toMatchObject({ test_event_code: 'TEST1' });
  });

  it('lets server events be turned off even after the token is removed', () => {
    show({ ...ON, server_enabled: true });
    render(<MetaTrackingPage />);
    expect(serverSwitch()).toBeEnabled();
  });

  it('will not turn server events on while tracking is off', async () => {
    show({ ...OFF, token_configured: true });
    render(<MetaTrackingPage />);

    fireEvent.click(serverSwitch());
    fireEvent.click(saveButton());

    expect(await screen.findByText(/turn tracking on before turning server events on/i)).toBeInTheDocument();
    expect(mutateAsync).not.toHaveBeenCalled();
  });

  it('refuses a Test Event Code with spaces or symbols', async () => {
    show(ON_WITH_TOKEN);
    render(<MetaTrackingPage />);

    fireEvent.change(screen.getByLabelText('Test Event Code'), { target: { value: 'TEST 1!' } });
    fireEvent.click(saveButton());

    expect(await screen.findByText(/only letters, digits/i)).toBeInTheDocument();
    expect(mutateAsync).not.toHaveBeenCalled();
  });

  it('shows the saved Test Event Code', () => {
    show({ ...ON_WITH_TOKEN, test_event_code: 'TEST12345' });
    render(<MetaTrackingPage />);
    expect(screen.getByLabelText('Test Event Code')).toHaveValue('TEST12345');
  });

  it('runs Test connection and shows the result', () => {
    show(ON_WITH_TOKEN);
    testState = { data: { ok: true, message: 'Connected to Cinematic Pixel.' }, isPending: false, isError: false };
    render(<MetaTrackingPage />);

    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));

    expect(testMutate).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Connected to Cinematic Pixel.')).toHaveClass('text-green-700');
  });

  it('shows a failed test in red', () => {
    show(ON_WITH_TOKEN);
    testState = { data: { ok: false, message: 'Meta refused the request (HTTP 400).' }, isPending: false, isError: false };
    render(<MetaTrackingPage />);
    expect(screen.getByText('Meta refused the request (HTTP 400).')).toHaveClass('text-red-600');
  });

  it('shows the 7-day summary', () => {
    show(ON_WITH_TOKEN);
    summary = {
      data: { sent: 12, waiting: 1, failed: 2, last_sent_at: '2026-12-04T10:00:00Z', last_failed_at: null },
      isLoading: false,
      isError: false,
    };
    render(<MetaTrackingPage />);

    expect(screen.getByText('Sent').nextSibling).toHaveTextContent('12');
    expect(screen.getByText('Waiting').nextSibling).toHaveTextContent('1');
    expect(screen.getByText('Failed').nextSibling).toHaveTextContent('2');
    expect(screen.getByText(/last sent/i)).toBeInTheDocument();
  });

  it('says when nothing has been sent yet', () => {
    render(<MetaTrackingPage />);
    expect(screen.getByText(/nothing sent yet/i)).toBeInTheDocument();
  });
});

describe('metaFormSchema', () => {
  const base = { enabled: false, pixel_id: '', server_enabled: false, test_event_code: '' };

  it('lets tracking stay off with no Pixel ID', () => {
    expect(metaFormSchema.safeParse(base).success).toBe(true);
  });
  it('allows a Pixel ID with tracking off', () => {
    expect(metaFormSchema.safeParse({ ...base, pixel_id: '123' }).success).toBe(true);
  });
  it.each(['abc', '12 34', '1'.repeat(33)])('rejects the Pixel ID %s', (pixel) => {
    expect(metaFormSchema.safeParse({ ...base, pixel_id: pixel }).success).toBe(false);
  });
  it('needs tracking on for server events', () => {
    expect(metaFormSchema.safeParse({ ...base, server_enabled: true }).success).toBe(false);
    expect(
      metaFormSchema.safeParse({ ...base, enabled: true, pixel_id: '1', server_enabled: true })
        .success,
    ).toBe(true);
  });
  it('treats a disabled server switch as unchanged', () => {
    expect(metaFormSchema.safeParse({ ...base, server_enabled: undefined }).success).toBe(true);
  });
  it.each(['TEST12345', 'test_1-a', ''])('accepts the Test Event Code %s', (code) => {
    expect(metaFormSchema.safeParse({ ...base, test_event_code: code }).success).toBe(true);
  });
  it.each(['TEST 1', '<x>', 'x'.repeat(65)])('rejects the Test Event Code %s', (code) => {
    expect(metaFormSchema.safeParse({ ...base, test_event_code: code }).success).toBe(false);
  });
});
