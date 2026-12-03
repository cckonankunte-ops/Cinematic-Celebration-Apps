import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { initMetaPixel, resetMetaPixelForTests, trackEvent } from './meta-pixel';

const SCRIPT = 'script[src="https://connect.facebook.net/en_US/fbevents.js"]';

function answer(body: unknown, ok = true) {
  return vi
    .spyOn(globalThis, 'fetch')
    .mockResolvedValue({ ok, json: async () => body } as Response);
}

/** Record what the page hands to the pixel (the stub queues calls until Meta's script loads). */
function calls(): unknown[][] {
  return window.fbq ? [...window.fbq.queue] : [];
}

describe('meta pixel loader', () => {
  beforeEach(() => resetMetaPixelForTests());
  afterEach(() => {
    vi.restoreAllMocks();
    resetMetaPixelForTests();
  });

  it('loads nothing when tracking is off', async () => {
    answer({ enabled: false, pixel_id: null });

    expect(await initMetaPixel()).toBe(false);

    expect(document.querySelector(SCRIPT)).toBeNull();
    expect(window.fbq).toBeUndefined();
  });

  it('starts the pixel and sends one PageView when tracking is on', async () => {
    answer({ enabled: true, pixel_id: '123456789012345' });

    expect(await initMetaPixel()).toBe(true);

    expect(document.querySelectorAll(SCRIPT)).toHaveLength(1);
    expect(calls()).toEqual([['init', '123456789012345'], ['track', 'PageView']]);
  });

  it('starts only once per page, however many callers ask', async () => {
    const fetchSpy = answer({ enabled: true, pixel_id: '123456789012345' });

    await Promise.all([initMetaPixel(), initMetaPixel(), initMetaPixel()]);
    await initMetaPixel();

    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll(SCRIPT)).toHaveLength(1);
    expect(calls().filter((c) => c[1] === 'PageView')).toHaveLength(1);
  });

  it.each([
    ['an error answer', () => answer({ enabled: true, pixel_id: '1' }, false)],
    ['an unreadable answer', () => answer(null)],
    ['a pixel id with letters', () => answer({ enabled: true, pixel_id: '12ab' })],
    ['no pixel id', () => answer({ enabled: true, pixel_id: null })],
    [
      'no answer at all',
      () => vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('offline')),
    ],
  ])('loads nothing after %s', async (_label, arrange) => {
    arrange();

    expect(await initMetaPixel()).toBe(false);

    expect(document.querySelector(SCRIPT)).toBeNull();
  });

  it('gives up on a slow answer instead of holding the page', async () => {
    vi.useFakeTimers();
    try {
      vi.spyOn(globalThis, 'fetch').mockImplementation(
        (_url, init) =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener('abort', () => reject(new Error('aborted')));
          }),
      );

      const started = initMetaPixel();
      await vi.advanceTimersByTimeAsync(3100);

      expect(await started).toBe(false);
      expect(document.querySelector(SCRIPT)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('sends an event with its id so Meta can ignore a duplicate', async () => {
    answer({ enabled: true, pixel_id: '123456789012345' });

    const sent = await trackEvent('Lead', { content_name: 'Silver' }, 'lead-abc');

    expect(sent).toBe(true);
    expect(calls().at(-1)).toEqual([
      'track',
      'Lead',
      { content_name: 'Silver' },
      { eventID: 'lead-abc' },
    ]);
  });

  it('sends nothing when tracking is off', async () => {
    answer({ enabled: false, pixel_id: null });

    expect(await trackEvent('Lead', {}, 'lead-abc')).toBe(false);
    expect(window.fbq).toBeUndefined();
  });
});
