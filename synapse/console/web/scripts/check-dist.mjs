// Fails the build if fixture data reached dist/. Usage: node scripts/check-dist.mjs [dir]
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { gzipSync } from 'node:zlib';
import { fileURLToPath } from 'node:url';

/* global console, process */
export const FORBIDDEN = ['synapse-fixture-data-v1', 'fixtureTransport', 'Ari Admin', 'card-lost', 'Caller ending 6042', 'Ines Duarte', 'Sol Supervisor', 'C4821', 'e-7f31c2'];

/** Pure: returns "file: marker" for every forbidden string found in any entry. */
export function scanEntries(entries) {
  return entries.flatMap(({ file, text }) => FORBIDDEN.filter((marker) => text.includes(marker)).map((marker) => `${file}: ${marker}`));
}

/** Directives a <meta> policy cannot carry, so only the header has them. */
export const HEADER_ONLY = ['frame-ancestors'];

const directivesOf = (policy) => policy.split(';').map((d) => d.trim()).filter(Boolean);

/** Pure: problems where the header policy and the meta policy differ in any shared directive, or the meta carries a header-only one. */
export function cspDrift(header, meta) {
  const shared = directivesOf(header).filter((d) => !HEADER_ONLY.includes(d.split(' ')[0]));
  const metaDirectives = directivesOf(meta);
  return [
    ...shared.filter((d) => !metaDirectives.includes(d)).map((d) => `meta lacks or changes: ${d}`),
    ...metaDirectives.filter((d) => !shared.includes(d)).map((d) => `meta has beyond the header: ${d}`),
  ];
}

/** Pure: a problem when the build ships font files without the OFL licence beside them (assets/IBM-Plex-LICENSE.txt). */
export function fontLicenceProblems(files) {
  const fonts = files.filter((f) => f.endsWith('.woff2'));
  if (fonts.length === 0) return ['no woff2 font files in the build'];
  return files.some((f) => f.replaceAll('\\', '/').endsWith('assets/IBM-Plex-LICENSE.txt')) ? [] : ['font files ship without assets/IBM-Plex-LICENSE.txt'];
}

/**
 * Bundle budget for what the browser loads before the first screen: the entry script plus every chunk index.html
 * modulepreloads, gzip level 9 each, summed. The entry alone hides shared chunks such as ui-*.js.
 * Advisory only: an over-ceiling load prints a warning and the build still passes. Fixture data, fonts and CSP stay hard failures.
 */
export const INITIAL_GZIP_BASELINE = 107_488;
export const INITIAL_GZIP_CEILING = 154_299; // +1_819 B (2026-12-13): livekit-client 2.23.0 to 2.26.3 (with @livekit/protocol 1.56.0), no app change; measured. Before that 152_480, +130 B (2026-12-08): the call list parses each call's live wall row (api/schemas.ts parseWallRow). Before that 152_350, +100 B (2026-12-08): the live stream says why a 4th tab is refused (429 probe and banner). Before that 152_250, +250 B from 152_000 (2026-12-08): toasts move into an open modal dialog (inert under it otherwise), toast Dismiss, empty Select locks

/** Pure: the module entry and the modulepreloaded chunks named in the built index.html, e.g. ["assets/index-abc.js", ...]. */
export function initialScripts(html) {
  return [...html.matchAll(/<(?:script[^>]*type="module"[^>]*src|link[^>]*rel="modulepreload"[^>]*href)="\/?([^"]+\.js)"/g)].map((m) => m[1]);
}

/** Pure: a problem when the gzipped initial load is over the ceiling. */
export function budgetProblems(bytes, ceiling = INITIAL_GZIP_CEILING) {
  return bytes > ceiling ? [`initial load is ${bytes} B gzip, over the ${ceiling} B ceiling`] : [];
}

export function readDist(dir) {
  return readdirSync(dir, { withFileTypes: true, recursive: true })
    .filter((entry) => entry.isFile())
    .map((entry) => {
      const file = join(entry.parentPath, entry.name);
      return { file, text: readFileSync(file, 'utf8') };
    });
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const hits = scanEntries(readDist(process.argv[2] ?? 'dist'));
  if (hits.length > 0) {
    console.error(`Fixture data found in the build:\n${hits.join('\n')}`);
    process.exit(1);
  }
  const dir = process.argv[2] ?? 'dist';
  const fontProblems = fontLicenceProblems(readDist(dir).map((e) => e.file));
  if (fontProblems.length > 0) {
    console.error(`Fonts: ${fontProblems.join('; ')}`);
    process.exit(1);
  }
  if (!existsSync(join(dir, 'THIRD_PARTY_LICENSES.txt'))) {
    console.error('dist/THIRD_PARTY_LICENSES.txt is missing (vite plugin thirdPartyLicences)');
    process.exit(1);
  }
  const headerFile = join(dir, 'csp-header.txt');
  if (!existsSync(headerFile)) {
    console.error('dist/csp-header.txt is missing (run scripts/write-csp.mjs)');
    process.exit(1);
  }
  const meta = /<meta[^>]*http-equiv="Content-Security-Policy"[^>]*content="([^"]*)"/.exec(readFileSync(join(dir, 'index.html'), 'utf8'))?.[1];
  const drift =
    meta === undefined
      ? ['index.html has no CSP meta tag']
      : cspDrift(readFileSync(headerFile, 'utf8').trim(), meta.replaceAll('&#39;', "'").replaceAll('&amp;', '&'));
  if (drift.length > 0) {
    console.error(`CSP header and meta differ:\n${drift.join('\n')}`);
    process.exit(1);
  }
  const initial = initialScripts(readFileSync(join(dir, 'index.html'), 'utf8'));
  if (initial.length === 0) {
    console.error('index.html has no module entry script');
    process.exit(1);
  }
  const bytes = initial.reduce((sum, file) => sum + gzipSync(readFileSync(join(dir, file)), { level: 9 }).length, 0);
  const over = budgetProblems(bytes);
  if (over.length > 0) {
    console.warn(`Bundle budget warning (not failing): ${over.join('; ')}`);
  }
  console.log(`check-dist: no fixture data in the build; initial load ${bytes} B gzip in ${initial.length} files (ceiling ${INITIAL_GZIP_CEILING}, baseline ${INITIAL_GZIP_BASELINE})`);
}
