/**
 * Meta (Facebook / Instagram) pixel loader.
 *
 * The site is static, so whether to track (and which Pixel ID) is asked of the API
 * at run time. If tracking is off, or the API does not answer within 3 seconds, no
 * Meta script is loaded and nothing is sent. Any failure here must never affect the
 * page or the booking flow, so everything is wrapped and resolves quietly.
 *
 * The promise is kept on `window` so every bundle that imports this module shares
 * one pixel: PageView fires once per page load, however many islands call us.
 */

import { buildUrl } from '../api';

const CONFIG_PATH = '/api/v1/public/meta-tracking/config';
const CONFIG_TIMEOUT_MS = 3000;
const SCRIPT_URL = 'https://connect.facebook.net/en_US/fbevents.js';
const PIXEL_ID = /^\d{1,32}$/;

type FbqFn = ((...args: unknown[]) => void) & {
  callMethod?: (...args: unknown[]) => void;
  queue: unknown[][];
  push: unknown;
  loaded: boolean;
  version: string;
};

declare global {
  interface Window {
    fbq?: FbqFn;
    _fbq?: FbqFn;
    __ccMetaPixel?: Promise<boolean>;
  }
}

export interface PublicMetaConfig {
  enabled: boolean;
  pixel_id: string | null;
}

/** Ask the API whether to track. Null on any failure or a slow answer. */
async function fetchConfig(): Promise<PublicMetaConfig | null> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), CONFIG_TIMEOUT_MS);
  try {
    const res = await fetch(buildUrl(CONFIG_PATH), {
      headers: { Accept: 'application/json' },
      signal: controller.signal,
    });
    if (!res.ok) {
      return null;
    }
    const body = (await res.json()) as Partial<PublicMetaConfig>;
    if (body.enabled === true && typeof body.pixel_id === 'string' && PIXEL_ID.test(body.pixel_id)) {
      return { enabled: true, pixel_id: body.pixel_id };
    }
    return null;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** Meta's standard stub: calls queue up until the real script arrives. */
function installFbq(): FbqFn {
  if (window.fbq) {
    return window.fbq;
  }
  const stub = function (...args: unknown[]): void {
    if (stub.callMethod) {
      stub.callMethod(...args);
    } else {
      stub.queue.push(args);
    }
  } as FbqFn;
  stub.push = stub;
  stub.loaded = true;
  stub.version = '2.0';
  stub.queue = [];
  window.fbq = stub;
  window._fbq = stub;

  const script = document.createElement('script');
  script.async = true;
  script.src = SCRIPT_URL;
  // A blocked or failed script is fine: events just stay queued and unsent.
  script.onerror = () => script.remove();
  document.head.appendChild(script);
  return stub;
}

async function start(): Promise<boolean> {
  const config = await fetchConfig();
  if (!config || !config.pixel_id) {
    return false;
  }
  const fbq = installFbq();
  fbq('init', config.pixel_id);
  fbq('track', 'PageView');
  return true;
}

/**
 * Start the pixel once per page load. Resolves true when tracking is on and the
 * pixel was started, false otherwise (never rejects).
 */
export function initMetaPixel(): Promise<boolean> {
  if (typeof window === 'undefined') {
    return Promise.resolve(false);
  }
  if (!window.__ccMetaPixel) {
    window.__ccMetaPixel = start().catch(() => false);
  }
  return window.__ccMetaPixel;
}

/**
 * Send one standard event. `eventId` lets Meta ignore a duplicate of the same
 * event (and match it with a server copy later). Resolves true if it was handed to
 * the pixel, false when tracking is off or anything went wrong.
 */
export async function trackEvent(
  name: 'Lead' | 'ViewContent' | 'Purchase',
  params: Record<string, string | number> = {},
  eventId?: string,
): Promise<boolean> {
  try {
    const on = await initMetaPixel();
    if (!on || !window.fbq) {
      return false;
    }
    if (eventId) {
      window.fbq('track', name, params, { eventID: eventId });
    } else {
      window.fbq('track', name, params);
    }
    return true;
  } catch {
    return false;
  }
}

/** Test helper: forget the started pixel so a test can start from scratch. */
export function resetMetaPixelForTests(): void {
  delete window.__ccMetaPixel;
  delete window.fbq;
  delete window._fbq;
  document
    .querySelectorAll(`script[src="${SCRIPT_URL}"]`)
    .forEach((el) => el.remove());
}
