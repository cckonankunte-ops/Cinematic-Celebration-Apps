/**
 * Browser details sent with a lead, enquiry or booking so the server's Meta event
 * can be matched to the same person (part2-requirements R8).
 *
 * - `_fbp`: the Meta pixel's browser cookie (set only when the pixel is loaded).
 * - `_fbc`: the ad-click cookie; when it is missing but the visitor arrived from a
 *   Meta ad, it is rebuilt from the stored `fbclid` in Meta's `fb.1.<ms>.<fbclid>` form.
 * - `source_url`: the page address without its query string or fragment.
 *
 * No name, phone or email is ever read here. Values that do not look right are
 * left out (the API drops them too). Never throws.
 */

import type { MetaIn } from '../api';
import { readLanding } from '../landing';

const FBP = /^fb\.\d\.\d+\.\d+$/;
const FBC = /^fb\.\d\.\d+\..+$/;
const FBP_MAX = 200;
const FBC_MAX = 700;
const URL_MAX = 2000;

function readCookie(name: string): string | undefined {
  try {
    for (const part of document.cookie.split(';')) {
      const eq = part.indexOf('=');
      if (eq === -1) continue;
      if (part.slice(0, eq).trim() === name) {
        const value = decodeURIComponent(part.slice(eq + 1).trim());
        return value || undefined;
      }
    }
  } catch {
    // Cookies blocked or malformed: nothing to send.
  }
  return undefined;
}

function fbcFromLanding(): string | undefined {
  const landing = readLanding();
  if (!landing?.fbclid) return undefined;
  const at = Date.parse(landing.landed_at);
  const ms = Number.isNaN(at) ? Date.now() : at;
  return `fb.1.${ms}.${landing.fbclid}`;
}

function pageUrl(): string | undefined {
  try {
    const { origin, pathname } = window.location;
    return `${origin}${pathname}`.slice(0, URL_MAX);
  } catch {
    return undefined;
  }
}

/** The `meta` object for a request body, or undefined when there is nothing to send. */
export function readMetaContext(): MetaIn | undefined {
  try {
    const meta: MetaIn = {};
    const fbp = readCookie('_fbp');
    if (fbp && fbp.length <= FBP_MAX && FBP.test(fbp)) meta.fbp = fbp;
    const fbc = readCookie('_fbc') ?? fbcFromLanding();
    if (fbc && fbc.length <= FBC_MAX && FBC.test(fbc)) meta.fbc = fbc;
    const url = pageUrl();
    if (url) meta.source_url = url;
    return Object.keys(meta).length > 0 ? meta : undefined;
  } catch {
    return undefined;
  }
}
