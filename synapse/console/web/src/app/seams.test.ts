import { describe, expect, it } from 'vitest';
import { PERMISSIONS } from '@/api/types';
import navByRoles from '@/api/nav-by-roles.json';
import { fixtureUsers } from '@/api/fixtures/data';
import { routes } from './routes';
import { findRoute } from './RouteOutlet';
import { inNav } from '@/auth';
import { navIcon } from '@/ui';

// nav-by-roles.json is generated from the server's routes_table.py (python -m synapse.console nav-fixture)
// and checked for staleness, so it is the server's permission and nav set.
const server = Object.values(navByRoles) as { permissions: string[]; nav: { path: string; icon: string }[] }[];
const serverPermissions = new Set(server.flatMap((r) => r.permissions));
const serverPaths = new Set(server.flatMap((r) => r.nav.map((n) => n.path)));

// Permissions from spec 4.2 whose gateway routes are not built yet. Remove a name here when the server gains it.
const notServedYet: string[] = [];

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

  it('every nav icon the server sends is a set icon or a mapped alias, never the fallback', () => {
    const icons = new Set(server.flatMap((r) => r.nav.map((n) => n.icon)));
    expect([...icons].filter((icon) => navIcon(icon) === undefined)).toEqual([]);
  });

  it('Tools and Settings, side by side in the admin nav, do not share a glyph', () => {
    const admin = (navByRoles as Record<string, { nav: { id: string; icon: string }[] }>)['admin']?.nav ?? [];
    const glyph = (id: string) => navIcon(admin.find((n) => n.id === id)?.icon ?? '');
    expect(glyph('tools')).toBeDefined();
    expect(glyph('settings')).toBeDefined();
    expect(glyph('tools')).not.toBe(glyph('settings'));
  });

  it('every nav path the server returns resolves to a route', () => {
    expect([...serverPaths].filter((p) => findRoute(p) === undefined)).toEqual([]);
  });

  it('every route the server nav is meant to reach is in the nav of a role holding its permission', () => {
    const stranded = routes
      .filter((r) => r.permission !== null)
      .filter((r) => !server.some((role) => role.permissions.includes(r.permission as string) && inNav(role as never, (r.navPath ?? r.path).replace(/:\w+/g, 'x'))))
      .map((r) => r.path);
    // A route whose NAV row has not landed yet goes here; remove it when the row lands.
    const awaitingOwnerDecision: string[] = [];
    expect(stranded.filter((p) => !awaitingOwnerDecision.includes(p))).toEqual([]);
    expect(awaitingOwnerDecision.filter((p) => !stranded.includes(p))).toEqual([]);
  });

  it('the builder workspace is the one place that reaches the flow editor, and only through its index', () => {
    const builder = import.meta.glob<string>('/src/features/builder/**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true });
    const uses = Object.entries(builder).flatMap(([path, source]) => [...source.matchAll(/from '([^']*features\/flows[^']*)'/g)].map((m) => ({ path, target: m[1] })));
    expect(uses.length).toBeGreaterThan(0);
    expect(uses.filter((u) => !u.path.startsWith('/src/features/builder/workspace/') || u.target !== '@/features/flows/editor')).toEqual([]);
  });
});
