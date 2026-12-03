import '@testing-library/jest-dom';
import { beforeEach } from 'vitest';

// The Meta pixel asks the API whether to track. Tests must never make that call
// (or load Meta's script), so every test starts with tracking "off". Tests of the
// pixel itself reset this and supply their own fetch.
beforeEach(() => {
  (window as unknown as { __ccMetaPixel?: Promise<boolean> }).__ccMetaPixel =
    Promise.resolve(false);
});
