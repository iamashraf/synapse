import { describe, expect, it } from 'vitest';
import { PERMISSIONS } from '@/api/types';
import navByRoles from '@/api/nav-by-roles.json';
import { fixtureUsers } from '@/api/fixtures/data';
import { routes } from './routes';
import { findRoute } from './RouteOutlet';

// nav-by-roles.json is generated from the server's routes_table.py (python -m synapse.console nav-fixture)
// and checked for staleness, so it is the server's permission and nav set.
const server = Object.values(navByRoles) as { permissions: string[]; nav: { path: string }[] }[];
const serverPermissions = new Set(server.flatMap((r) => r.permissions));
const serverPaths = new Set(server.flatMap((r) => r.nav.map((n) => n.path)));

// Permissions from spec 4.2 whose gateway routes are not built yet. Remove a name here when the server gains it.
const notServedYet = ['answer.read', 'document.approve', 'admin.erasure.run', 'audit.read'];

describe('web/gateway seams', () => {
  it('every web permission is a gateway permission, or listed as not served yet', () => {
    const unknown = PERMISSIONS.filter((p) => !serverPermissions.has(p) && !notServedYet.includes(p));
    expect(unknown).toEqual([]);
  });

  it('the not-served-yet list holds no name the server already sends', () => {
    expect(notServedYet.filter((p) => serverPermissions.has(p))).toEqual([]);
  });

  it('every route permission is one the server grants some role, or listed as not served yet', () => {
    const used = routes.map((r) => r.permission).filter((p): p is NonNullable<typeof p> => p !== null);
    expect(used.filter((p) => !serverPermissions.has(p) && !notServedYet.includes(p))).toEqual([]);
  });

  it('the quality screens are reachable by a role the server grants reviews.read', () => {
    const q = routes.filter((r) => r.path.startsWith('/quality')).map((r) => r.permission);
    expect(q.length).toBeGreaterThan(0);
    expect(q.every((p) => p !== null && serverPermissions.has(p))).toBe(true);
  });

  it('every route and fixture permission is a declared web permission', () => {
    const declared = new Set<string>(PERMISSIONS);
    const used = [...routes.map((r) => r.permission), ...Object.values(fixtureUsers).flatMap((u) => u.permissions)];
    expect(used.filter((p) => p !== null && !declared.has(p))).toEqual([]);
  });

  it('every nav path the server returns resolves to a route', () => {
    expect([...serverPaths].filter((p) => findRoute(p) === undefined)).toEqual([]);
  });
});
