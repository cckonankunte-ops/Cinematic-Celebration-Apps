import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import {
  randomId,
  resetEventsForTests,
  trackLead,
  trackPurchase,
  trackViewContent,
} from './events';
import * as pixel from './meta-pixel';

describe('tracking events', () => {
  let send: MockInstance<typeof pixel.trackEvent>;

  beforeEach(() => {
    resetEventsForTests();
    send = vi.spyOn(pixel, 'trackEvent').mockResolvedValue(true);
  });
  afterEach(() => vi.restoreAllMocks());

  it('sends a Lead with the API id as is and the plan name', async () => {
    expect(await trackLead('lead-abc123', 'Silver')).toBe(true);

    expect(send).toHaveBeenCalledWith('Lead', { content_name: 'Silver' }, 'lead-abc123');
  });

  it.each([null, undefined, '', 'tok-1', 'enquiry-1'])(
    'sends no Lead without an API Lead id (%s)',
    async (id) => {
      expect(await trackLead(id, 'Silver')).toBe(false);
      expect(send).not.toHaveBeenCalled();
    },
  );

  it('counts a person once however many times they are reported', async () => {
    await trackLead('lead-1');
    await trackLead('lead-1', 'Gold');
    await Promise.all([trackLead('lead-2'), trackLead('lead-2')]);

    expect(send).toHaveBeenCalledTimes(2);
  });

  it('remembers across page loads, and retries if Meta was not reachable', async () => {
    send.mockResolvedValueOnce(false);
    expect(await trackLead('lead-1')).toBe(false); // tracking off: not remembered

    send.mockResolvedValue(true);
    expect(await trackLead('lead-1')).toBe(true); // can still be sent later
    expect(await trackLead('lead-1')).toBe(false); // but only once
  });

  it('sends a Purchase for what was actually paid, in rupees', async () => {
    expect(await trackPurchase('tok-1', 50000, 'Silver')).toBe(true);

    expect(send).toHaveBeenCalledWith(
      'Purchase',
      { value: 500, currency: 'INR', content_name: 'Silver', content_type: 'product' },
      'purchase-tok-1',
    );
  });

  it('sends a Purchase once', async () => {
    await trackPurchase('tok-1', 50000, 'Silver');
    await trackPurchase('tok-1', 50000, 'Silver');

    expect(send).toHaveBeenCalledTimes(1);
  });

  it.each([0, -100, Number.NaN])('sends no Purchase for an amount of %s', async (paise) => {
    expect(await trackPurchase('tok-1', paise, 'Silver')).toBe(false);
    expect(send).not.toHaveBeenCalled();
  });

  it('reports a plan view once per plan per page', async () => {
    await trackViewContent(7, 'Silver');
    await trackViewContent(7, 'Silver');
    await trackViewContent(8, 'Gold');

    expect(send).toHaveBeenCalledTimes(2);
    expect(send).toHaveBeenCalledWith('ViewContent', {
      content_name: 'Silver',
      content_type: 'product',
    });
  });

  it('never puts contact details or a booking reference in an event', async () => {
    await trackLead('lead-1', 'Silver');
    await trackPurchase('tok-1', 50000, 'Silver');

    const everything = JSON.stringify(send.mock.calls);
    expect(everything).not.toMatch(/phone|email|98765|@|CC-/i);
  });

  it('makes distinct ids', () => {
    expect(randomId()).not.toBe(randomId());
  });
});
