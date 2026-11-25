import { describe, expect, it } from 'vitest';
import { FORBIDDEN, cspDrift, scanEntries } from '../scripts/check-dist.mjs';

describe('check-dist scan', () => {
  it('passes a clean build', () => {
    expect(scanEntries([{ file: 'assets/index.js', text: 'console.log("hello")' }])).toEqual([]);
  });
  it.each(['synapse-fixture-data-v1', 'fixtureTransport', 'Ari Admin', 'card-lost'])('names the file holding %s', (marker) => {
    const hits = scanEntries([{ file: 'assets/ok.js', text: 'ok' }, { file: 'assets/index.js', text: `x="${marker}"` }]);
    expect(hits).toEqual([`assets/index.js: ${marker}`]);
  });
});

describe('check-dist marker list', () => {
  it('pins the forbidden markers exactly, so one cannot be dropped silently', () => {
    expect([...FORBIDDEN]).toEqual(['synapse-fixture-data-v1', 'fixtureTransport', 'Ari Admin', 'card-lost', 'Caller ending 6042', 'Ines Duarte', 'Sol Supervisor', 'C4821', 'e-7f31c2']);
  });
  it.each(['Caller ending 6042', 'Ines Duarte', 'Sol Supervisor', 'C4821', 'e-7f31c2'])('flags %s', (marker) => {
    expect(scanEntries([{ file: 'a.js', text: marker }])).toEqual([`a.js: ${marker}`]);
  });
});

describe('check-dist CSP comparison', () => {
  const header = "default-src 'none'; connect-src 'self'; frame-ancestors 'none'";
  it('accepts a meta that is the header without its header-only directives', () => {
    expect(cspDrift(header, "default-src 'none'; connect-src 'self'")).toEqual([]);
  });
  it('flags a changed, missing or extra shared directive', () => {
    expect(cspDrift(header, "default-src 'none'; connect-src 'self' https://x")).toHaveLength(2);
    expect(cspDrift(header, "default-src 'none'")).toEqual(["meta lacks or changes: connect-src 'self'"]);
    expect(cspDrift(header, "default-src 'none'; connect-src 'self'; img-src *")).toEqual(['meta has beyond the header: img-src *']);
  });
  it('flags frame-ancestors in the meta', () => {
    expect(cspDrift(header, header)).toEqual(["meta has beyond the header: frame-ancestors 'none'"]);
  });
});
