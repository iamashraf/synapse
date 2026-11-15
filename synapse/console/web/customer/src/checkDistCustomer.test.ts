import { describe, expect, it } from 'vitest';
import { CUSTOMER_MARKERS, DEMO_PHONE, scanEntries } from '../../scripts/check-dist-customer.mjs';

const entry = (text: string) => [{ file: 'dist-customer/assets/index.js', text }];

describe('check-dist-customer scanner', () => {
  it.each(['synapse-fixture-data-v1', 'fixtureTransport', 'Ari Admin', 'card-lost', '/api/users', '/api/flows', 'flows.publish', 'RoleSwitcher', 'Wayfind', 'features/builder'])(
    'flags the staff or fixture marker %s',
    (marker) => {
      expect(scanEntries(entry(`x ${marker} y`), {})).toHaveLength(1);
    },
  );
  it('flags demo-phone strings when the flag is off and allows them when it is on', () => {
    for (const marker of DEMO_PHONE) {
      expect(scanEntries(entry(marker), { demoPhone: false })).toHaveLength(1);
      expect(scanEntries(entry(marker), { demoPhone: true })).toEqual([]);
    }
  });
  it('passes clean customer code', () => {
    expect(scanEntries(entry('X-Synapse-Customer /customer/session'), {})).toEqual([]);
  });
  it('customer markers are detectable in a staff build', () => {
    const hits = scanEntries([{ file: 'dist/assets/a.js', text: 'fetch("/customer/session")' }], { markers: CUSTOMER_MARKERS });
    expect(hits).toEqual(['dist/assets/a.js: /customer/session']);
  });
});
