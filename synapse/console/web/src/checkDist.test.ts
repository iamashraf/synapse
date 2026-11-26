import { describe, expect, it } from 'vitest';
import { ENTRY_GZIP_BASELINE, ENTRY_GZIP_CEILING, FORBIDDEN, budgetProblems, cspDrift, entryScript, fontLicenceProblems, scanEntries } from '../scripts/check-dist.mjs';
import { runtimePackages } from '../thirdPartyLicences';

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

describe('check-dist bundle budget (ADR 0084)', () => {
  it('finds the module entry in the built index.html', () => {
    expect(entryScript('<script type="module" crossorigin src="/assets/index-Ab1.js"></script>')).toBe('assets/index-Ab1.js');
    expect(entryScript('<p>no script</p>')).toBeUndefined();
  });
  it('fails an entry over the ceiling and passes one at it', () => {
    expect(budgetProblems(ENTRY_GZIP_CEILING)).toEqual([]);
    expect(budgetProblems(ENTRY_GZIP_CEILING + 1)).toEqual([`entry chunk is ${ENTRY_GZIP_CEILING + 1} B gzip, over the ${ENTRY_GZIP_CEILING} B ceiling`]);
  });
  it('records the pre-Base UI baseline, and the ceiling is a deliberate number above it', () => {
    expect(ENTRY_GZIP_BASELINE).toBe(77_331);
    expect(ENTRY_GZIP_CEILING).toBeGreaterThan(ENTRY_GZIP_BASELINE);
  });
});

describe('third-party licences', () => {
  it('lists runtime packages only, nested ones by their own name', () => {
    const lock = { packages: { '': {}, 'node_modules/a': { version: '1', license: 'MIT' }, 'node_modules/b': { dev: true }, 'node_modules/a/node_modules/c': { version: '2' }, 'node_modules/p': { peer: true } } };
    expect(runtimePackages(lock).map((p) => p.name)).toEqual(['a', 'c']);
  });
});
