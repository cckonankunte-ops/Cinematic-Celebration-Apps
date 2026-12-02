/**
 * Cashfree hosted checkout, loaded only when a customer actually pays online.
 *
 * The SDK script is NOT part of our bundle: it is added to the page on demand
 * so the booking page stays small. Checkout redirects the same tab to Cashfree
 * and back to the booking-status page (the order's return URL).
 */

const SDK_URL = 'https://sdk.cashfree.com/js/v3/cashfree.js';

export type CheckoutMode = 'sandbox' | 'production';

interface CashfreeInstance {
  checkout(options: {
    paymentSessionId: string;
    redirectTarget: '_self' | '_blank' | '_top' | '_modal';
  }): Promise<unknown>;
}

type CashfreeFactory = (config: { mode: CheckoutMode }) => CashfreeInstance;

declare global {
  interface Window {
    Cashfree?: CashfreeFactory;
  }
}

let loading: Promise<CashfreeFactory> | null = null;

/** Add the SDK script once; resolves with its factory function. */
export function loadCashfreeSdk(): Promise<CashfreeFactory> {
  if (window.Cashfree) {
    return Promise.resolve(window.Cashfree);
  }
  if (loading) {
    return loading;
  }
  loading = new Promise<CashfreeFactory>((resolve, reject) => {
    const script = document.createElement('script');
    script.src = SDK_URL;
    script.async = true;
    script.onload = () => {
      if (window.Cashfree) {
        resolve(window.Cashfree);
      } else {
        loading = null;
        reject(new Error('Payment library did not start.'));
      }
    };
    script.onerror = () => {
      loading = null; // allow a retry
      script.remove();
      reject(new Error('Could not load the payment library.'));
    };
    document.head.appendChild(script);
  });
  return loading;
}

/** Open the hosted checkout in this tab. Rejects if the SDK cannot load. */
export async function openCheckout(
  paymentSessionId: string,
  mode: CheckoutMode,
): Promise<void> {
  const factory = await loadCashfreeSdk();
  await factory({ mode }).checkout({
    paymentSessionId,
    redirectTarget: '_self',
  });
}

/** Narrow the API's free-text mode to what the SDK accepts. */
export function toCheckoutMode(mode: string | null | undefined): CheckoutMode {
  return mode === 'production' ? 'production' : 'sandbox';
}
