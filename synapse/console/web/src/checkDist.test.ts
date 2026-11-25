import { describe, expect, it } from 'vitest';
import { FORBIDDEN, cspDrift, fontLicenceProblems, scanEntries } from '../scripts/check-dist.mjs';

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

describe('check-dist font licence', () => {
  it('passes fonts with the licence beside them', () => {
    expect(fontLicenceProblems(['dist/assets/IBMPlexSans-Regular-abc.woff2', 'dist/assets/IBM-Plex-LICENSE.txt'])).toEqual([]);
  });
  it('fails fonts without the licence, and a build with no fonts', () => {
    expect(fontLicenceProblems(['dist/assets/IBMPlexSans-Regular-abc.woff2'])).toEqual(['font files ship without assets/IBM-Plex-LICENSE.txt']);
    expect(fontLicenceProblems(['dist/index.html'])).toEqual(['no woff2 font files in the build']);
  });
});
