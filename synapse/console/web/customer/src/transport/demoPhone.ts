/** Demo only: reads the one-time code the gateway keeps for the demo phone. Built only under VITE_DEMO_PHONE. */
import type { DemoPhone } from './types';

export function createDemoPhone(): DemoPhone {
  return {
    async read() {
      try {
        const res = await fetch('/customer/demo-phone', { credentials: 'same-origin', headers: { 'X-Synapse-Customer': '1' } });
        if (!res.ok) return undefined;
        const body = (await res.json()) as { code?: unknown; contact_last2?: unknown };
        return typeof body.code === 'string' && typeof body.contact_last2 === 'string' ? { code: body.code, contactLast2: body.contact_last2 } : undefined;
      } catch {
        return undefined;
      }
    },
  };
}
