// Fails the build if staff code, fixture data or (flag off) demo-phone strings reached dist-customer/.
// Usage: node scripts/check-dist-customer.mjs [dir]. VITE_DEMO_PHONE=1 allows the demo-phone strings.
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { cspDrift, fontLicenceProblems, readDist } from './check-dist.mjs';

/* global console, process */
export const FORBIDDEN = [
  'synapse-fixture-data-v1', 'fixtureTransport', 'Ari Admin', 'card-lost',
  '/api/users', '/api/flows', '/api/lines', 'flows.publish', 'users.manage', 'nav-by-roles', 'RoleSwitcher', 'Wayfind', 'features/builder',
];
export const DEMO_PHONE = ['Demo phone', 'otp_outbox'];
/** Markers of the customer page: none may appear in the staff console build. */
export const CUSTOMER_MARKERS = ['X-Synapse-Customer', '/customer/session', 'syn_cust'];

/** Pure: "file: marker" for every marker found in any entry. */
export function scanEntries(entries, { demoPhone = false, markers = [...FORBIDDEN, ...(demoPhone ? [] : DEMO_PHONE)] } = {}) {
  return entries.flatMap(({ file, text }) => markers.filter((marker) => text.includes(marker)).map((marker) => `${file}: ${marker}`));
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const dir = process.argv[2] ?? 'dist-customer';
  const fail = (title, lines) => {
    console.error(`${title}\n${lines.join('\n')}`);
    process.exit(1);
  };
  const hits = scanEntries(readDist(dir), { demoPhone: process.env.VITE_DEMO_PHONE === '1' });
  if (hits.length > 0) fail('Forbidden strings found in the customer build:', hits);
  const fontProblems = fontLicenceProblems(readDist(dir).map((e) => e.file));
  if (fontProblems.length > 0) fail('Fonts:', fontProblems);
  if (existsSync('dist')) {
    const leaks = scanEntries(readDist('dist'), { markers: CUSTOMER_MARKERS });
    if (leaks.length > 0) fail('Customer code found in the staff console build:', leaks);
  }
  if (!existsSync(join(dir, 'THIRD_PARTY_LICENSES.txt'))) fail('dist-customer/THIRD_PARTY_LICENSES.txt is missing (vite plugin thirdPartyLicences)', []);
  const headerFile = join(dir, 'csp-header.txt');
  if (!existsSync(headerFile)) fail('dist-customer/csp-header.txt is missing (run scripts/write-csp-customer.mjs)', []);
  const meta = /<meta[^>]*http-equiv="Content-Security-Policy"[^>]*content="([^"]*)"/.exec(readFileSync(join(dir, 'index.html'), 'utf8'))?.[1];
  const drift =
    meta === undefined
      ? ['index.html has no CSP meta tag']
      : cspDrift(readFileSync(headerFile, 'utf8').trim(), meta.replaceAll('&#39;', "'").replaceAll('&amp;', '&'));
  if (drift.length > 0) fail('CSP header and meta differ:', drift);
  console.log('check-dist-customer: clean');
}
