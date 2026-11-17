// Pure (no playwright, no network) pieces of the demo harness: role table, roster parsing, D11 expectations from nav-by-roles.json.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

export const ROLES = { admin: 'demo-admin-1', supervisor: 'demo-sup-1', agent: 'demo-agent-1', superuser: 'superuser' };
const NAV = resolve(import.meta.dirname, '../../synapse/console/web/src/api/nav-by-roles.json');
export const navByRoles = () => JSON.parse(readFileSync(NAV, 'utf8'));

// username -> password from roster text. Table rows `| demo-x | roles | id | team | password | code |` and the
// bootstrap section's tab rows `superuser<TAB>superuser<TAB>password`. Returns passwords only to the caller; never logs them.
export function parseRoster(text) {
  const out = {};
  for (const line of text.split('\n')) {
    if (line.startsWith('|')) {
      const c = line.split('|').map((x) => x.trim());
      if (c.length === 8 && (c[1].startsWith('demo-') || c[1] === ROLES.superuser)) out[c[1]] = c[5];
    } else {
      const t = line.split('\t');
      if (t.length === 3 && t[0] === ROLES.superuser && t[2]) out[t[0]] = t[2].trim();
    }
  }
  return out;
}

// What D11 expects for `role` on `path`, derived from the nav table: 'nav' (listed for the role), 'gated' (listed for
// some other role only, so the role must see the not-available gate), or null (in no role's nav: no expectation).
export function expectation(role, path, nav = navByRoles()) {
  if (nav[role].nav.some((n) => n.path === path)) return 'nav';
  return Object.values(nav).some((r) => r.nav.some((n) => n.path === path)) ? 'gated' : null;
}

export const navPaths = (role, nav = navByRoles()) => nav[role].nav.map((n) => n.path);
