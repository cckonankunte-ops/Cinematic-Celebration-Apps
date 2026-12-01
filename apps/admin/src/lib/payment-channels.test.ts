import { describe, expect, it } from 'vitest';

import {
  channelLabel,
  CHANNEL_DEFAULT_METHOD,
  DEFAULT_CHANNEL,
  FILTER_CHANNELS,
  MANUAL_CHANNELS,
  methodForChannel,
  methodOptionsForChannel,
} from './payment-channels';

describe('payment channels', () => {
  it('lists the manual channels without Cashfree', () => {
    expect(MANUAL_CHANNELS.map((c) => c.value)).toEqual([
      'cash',
      'shop_qr',
      'pos',
      'advance_qr',
      'other',
    ]);
  });

  it('defaults to Shop QR', () => {
    expect(DEFAULT_CHANNEL).toBe('shop_qr');
  });

  it('offers every channel, plus not specified, as a history filter', () => {
    expect(FILTER_CHANNELS).toEqual([
      'cash',
      'shop_qr',
      'pos',
      'advance_qr',
      'cashfree',
      'other',
      'unspecified',
    ]);
  });

  it('labels channels in plain words', () => {
    expect(channelLabel('shop_qr')).toBe('Shop QR');
    expect(channelLabel('pos')).toBe('POS machine');
    expect(channelLabel('advance_qr')).toBe('Advance QR');
    expect(channelLabel('cashfree')).toBe('Cashfree online');
  });

  it('reads an empty or missing channel as not specified', () => {
    expect(channelLabel(null)).toBe('Not specified');
    expect(channelLabel(undefined)).toBe('Not specified');
    expect(channelLabel('')).toBe('Not specified');
  });

  it('falls back to the raw value for an unknown future channel', () => {
    expect(channelLabel('new_gateway')).toBe('new_gateway');
  });

  it('asks for a method only for a POS machine or Other', () => {
    expect(methodOptionsForChannel('pos')).toEqual(['card', 'upi']);
    expect(methodOptionsForChannel('other')).toEqual(['other', 'upi', 'card']);
    expect(methodOptionsForChannel('cash')).toBeNull();
    expect(methodOptionsForChannel('shop_qr')).toBeNull();
    expect(methodOptionsForChannel('advance_qr')).toBeNull();
    expect(methodOptionsForChannel(undefined)).toBeNull();
  });

  it('never offers cash as a method where the channel is not Cash', () => {
    for (const channel of ['pos', 'other']) {
      expect(methodOptionsForChannel(channel)).not.toContain('cash');
    }
  });

  it('presets the usual method for each manual channel', () => {
    expect(CHANNEL_DEFAULT_METHOD).toEqual({
      cash: 'cash',
      shop_qr: 'upi',
      pos: 'card',
      advance_qr: 'upi',
      other: 'other',
    });
    expect(methodForChannel('pos')).toBe('card');
    expect(methodForChannel('cashfree')).toBeNull();
  });
});
