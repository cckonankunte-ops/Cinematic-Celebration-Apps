import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { LANDING_KEY, captureLanding } from '../landing';
import { readMetaContext } from './meta-context';

const FBP = 'fb.1.1558571054389.1098115397';
const FBC = 'fb.1.1554763741205.AbCdEfGhIjKlMnOpQrStUvWxYz1234567890';

function setCookie(name: string, value: string): void {
  document.cookie = `${name}=${value}; path=/`;
}

function clearCookies(): void {
  for (const part of document.cookie.split(';')) {
    const name = part.split('=')[0]?.trim();
    if (name) document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/`;
  }
}

const page = (): string => `${window.location.origin}${window.location.pathname}`;

describe('readMetaContext', () => {
  beforeEach(() => {
    clearCookies();
    window.localStorage.clear();
  });
  afterEach(() => clearCookies());

  it('sends the Meta cookies and the page address', () => {
    setCookie('_fbp', FBP);
    setCookie('_fbc', FBC);

    expect(readMetaContext()).toEqual({ fbp: FBP, fbc: FBC, source_url: page() });
  });

  it('sends only the page address when there are no cookies or ad click', () => {
    expect(readMetaContext()).toEqual({ source_url: page() });
  });

  it('rebuilds the click id from a stored fbclid when the cookie is missing', () => {
    const landed = new Date('2026-12-01T10:00:00Z');
    captureLanding('https://cinematiccelebration.in/?fbclid=IwAR123', '', landed);

    expect(readMetaContext()?.fbc).toBe(`fb.1.${landed.getTime()}.IwAR123`);
  });

  it('prefers the _fbc cookie over the stored fbclid', () => {
    captureLanding('https://cinematiccelebration.in/?fbclid=IwAR123', '', new Date());
    setCookie('_fbc', FBC);

    expect(readMetaContext()?.fbc).toBe(FBC);
  });

  it.each(['abc', 'fb.1.x.y', 'fb.12.1.2'])('drops a malformed _fbp cookie (%s)', (bad) => {
    setCookie('_fbp', bad);
    expect(readMetaContext()?.fbp).toBeUndefined();
  });

  it('drops a malformed _fbc cookie', () => {
    setCookie('_fbc', 'not-a-click');
    expect(readMetaContext()?.fbc).toBeUndefined();
  });

  it('never includes a query string', () => {
    window.history.pushState({}, '', '/booking?phone=9876543210#x');
    try {
      const url = readMetaContext()?.source_url ?? '';
      expect(url.endsWith('/booking')).toBe(true);
      expect(url).not.toContain('9876543210');
    } finally {
      window.history.pushState({}, '', '/');
    }
  });

  it('survives unreadable stored attribution', () => {
    window.localStorage.setItem(LANDING_KEY, '{not json');
    expect(() => readMetaContext()).not.toThrow();
  });
});
