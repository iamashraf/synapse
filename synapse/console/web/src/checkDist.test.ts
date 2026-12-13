import { describe, expect, it } from 'vitest';
import { FORBIDDEN, INITIAL_GZIP_BASELINE, INITIAL_GZIP_CEILING, budgetProblems, cspDrift, fontLicenceProblems, initialScripts, scanEntries } from '../scripts/check-dist.mjs';
import { bundledPackageNames, runtimePackages, withDependencies } from '../thirdPartyLicences';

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

describe('check-dist bundle budget', () => {
  it('counts the module entry and every modulepreloaded chunk, nothing else', () => {
    const html = '<script type="module" crossorigin src="/assets/index-Ab1.js"></script><link rel="modulepreload" crossorigin href="/assets/ui-x.js"><link rel="stylesheet" href="/assets/index.css">';
    expect(initialScripts(html)).toEqual(['assets/index-Ab1.js', 'assets/ui-x.js']);
    expect(initialScripts('<p>no script</p>')).toEqual([]);
  });
  it('reports a load over the ceiling (a warning, not a build failure) and none at it', () => {
    expect(budgetProblems(INITIAL_GZIP_CEILING)).toEqual([]);
    expect(budgetProblems(INITIAL_GZIP_CEILING + 1)).toEqual([`initial load is ${INITIAL_GZIP_CEILING + 1} B gzip, over the ${INITIAL_GZIP_CEILING} B ceiling`]);
  });
  it('records the pre-Base UI baseline, and the ceiling is a deliberate number above it', () => {
    expect(INITIAL_GZIP_BASELINE).toBe(107_488);
    expect(INITIAL_GZIP_CEILING).toBeGreaterThan(INITIAL_GZIP_BASELINE);
    expect(INITIAL_GZIP_CEILING - INITIAL_GZIP_BASELINE).toBeLessThanOrEqual(45_000 + 1_819); // the UI's 45 kB plus the livekit-client 2.26.3 growth
    expect(INITIAL_GZIP_CEILING).toBe(154_299);
  });
});

describe('third-party licences', () => {
  it('lists runtime packages only, nested ones by their own name', () => {
    const lock = { packages: { '': {}, 'node_modules/a': { version: '1', license: 'MIT' }, 'node_modules/b': { dev: true }, 'node_modules/a/node_modules/c': { version: '2' }, 'node_modules/p': { peer: true } } };
    expect(runtimePackages(lock).map((p) => p.name)).toEqual(['a', 'c']);
  });
  it('names the packages a build bundled from its module ids, scoped ones whole', () => {
    expect([...bundledPackageNames(['/w/node_modules/react/index.js', '/w/node_modules/@base-ui/react/esm/select/x.js', '/w/src/main.tsx', '/w/node_modules/a/node_modules/b/i.js'])]).toEqual(['react', '@base-ui/react', 'b']);
  });
  it('adds the lockfile dependencies of a shipped package, transitively, once', () => {
    const lock = { packages: { 'node_modules/livekit-client': { dependencies: { jose: '6' } }, 'node_modules/jose': { dependencies: { a: '1' } }, 'node_modules/a': { dependencies: { jose: '6' } } } };
    expect([...withDependencies(['livekit-client'], lock)]).toEqual(['livekit-client', 'jose', 'a']);
  });
});
