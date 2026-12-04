/**
 * The business events we tell Meta about, each sent at most once.
 *
 * - Lead: a visitor has given us their contact (a saved enquiry, or the first step
 *   of a booking) or has submitted a booking request. Several of these can belong
 *   to the same person, so the API hands out one Lead id per person and the
 *   browser fires with it; the server sends the same id, and Meta keeps one.
 * - ViewContent: a visitor looked at a plan.
 * - Purchase: the advance was paid online. Value is what was actually paid.
 *
 * Only plan names, amounts and opaque ids are sent. No phone number, email, name
 * or booking reference ever goes to Meta from the browser.
 */

import { trackEvent } from './meta-pixel';

const SENT_KEY = 'cc_meta_sent';
const SENT_LIMIT = 100;

const inFlight = new Set<string>();
const viewed = new Set<number>();

function readSent(): string[] {
  try {
    const raw = window.localStorage.getItem(SENT_KEY);
    const list: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list.filter((v): v is string => typeof v === 'string') : [];
  } catch {
    return [];
  }
}

function rememberSent(id: string): void {
  try {
    const next = [...readSent().filter((v) => v !== id), id].slice(-SENT_LIMIT);
    window.localStorage.setItem(SENT_KEY, JSON.stringify(next));
  } catch {
    // Storage blocked: the in-memory guard still prevents repeats on this page.
  }
}

function wasSent(id: string): boolean {
  return readSent().includes(id);
}

/** Send an event once per id, remembering it only when it really went out. */
async function sendOnce(
  name: 'Lead' | 'Purchase',
  id: string,
  params: Record<string, string | number>,
): Promise<boolean> {
  if (inFlight.has(id) || wasSent(id)) {
    return false;
  }
  inFlight.add(id);
  try {
    const sent = await trackEvent(name, params, id);
    if (sent) {
      rememberSent(id);
    }
    return sent;
  } finally {
    inFlight.delete(id);
  }
}

/**
 * A visitor became a lead. `eventId` is the full Lead id the API returned
 * (`lead-…`), the same one the server sends to Meta, so Meta counts the person
 * once. No id (a bot, or an older API) means no Lead is fired.
 */
export function trackLead(
  eventId: string | null | undefined,
  planName?: string | null,
): Promise<boolean> {
  if (!eventId || !eventId.startsWith('lead-')) {
    return Promise.resolve(false);
  }
  const params: Record<string, string | number> = {};
  if (planName) {
    params.content_name = planName;
  }
  return sendOnce('Lead', eventId, params);
}

/** A visitor chose or opened a plan. Once per plan per page load. */
export function trackViewContent(planId: number, planName: string): Promise<boolean> {
  if (viewed.has(planId)) {
    return Promise.resolve(false);
  }
  viewed.add(planId);
  return trackEvent('ViewContent', {
    content_name: planName,
    content_type: 'product',
  });
}

/** The online advance was paid. `paidPaise` is what the customer actually paid. */
export function trackPurchase(
  bookingToken: string,
  paidPaise: number,
  planName: string,
): Promise<boolean> {
  if (!Number.isFinite(paidPaise) || paidPaise <= 0) {
    return Promise.resolve(false);
  }
  return sendOnce('Purchase', `purchase-${bookingToken}`, {
    value: Math.round(paidPaise) / 100,
    currency: 'INR',
    content_name: planName,
    content_type: 'product',
  });
}

/** A short random id (kept for callers that need one; Lead ids come from the API). */
export function randomId(): string {
  try {
    return window.crypto.randomUUID();
  } catch {
    return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
  }
}

/** Test helper. */
export function resetEventsForTests(): void {
  inFlight.clear();
  viewed.clear();
  try {
    window.localStorage.removeItem(SENT_KEY);
  } catch {
    // Nothing to clear.
  }
}
