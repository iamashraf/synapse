import { describe, expect, it } from 'vitest';
import { scanEntries } from '../scripts/check-dist.mjs';

describe('check-dist scan', () => {
  it('passes a clean build', () => {
    expect(scanEntries([{ file: 'assets/index.js', text: 'console.log("hello")' }])).toEqual([]);
  });
  it.each(['synapse-fixture-data-v1', 'fixtureTransport', 'Ari Admin', 'card-lost'])('names the file holding %s', (marker) => {
    const hits = scanEntries([{ file: 'assets/ok.js', text: 'ok' }, { file: 'assets/index.js', text: `x="${marker}"` }]);
    expect(hits).toEqual([`assets/index.js: ${marker}`]);
  });
});
