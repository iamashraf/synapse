/**
 * Fixture mode for the Users screen: a Transport wrapper that answers /api/users* and /api/teams* from typed fake data and
 * passes everything else to the base fixture transport. The shared fixtures have no users routes, and signed-in fixture users
 * hold no users.* permissions, so /api/me is topped up here with the backend's role table (routes_table.py).
 * Fake data only: staff ids and names are made up and the invite code is an obviously fake pattern.
 */
import { getFixtureUser, fixtureLatency } from '@/api/fixtures/control';
import type { Transport, TransportRequest } from '@/api';
import { ROLE_ORDER, type UserRole } from './queries';

type Status = 'invited' | 'active' | 'disabled';
interface Person {
  id: string;
  staff_id: string;
  name: string;
  roles: UserRole[];
  status: Status;
  created_at: string;
  invite_expires_at: string | null;
  team: string | null;
}
interface Team { id: string; name: string }

const HOUR = 3_600_000;
const iso = (ms: number) => new Date(ms).toISOString().replace(/\.\d+Z$/, 'Z');
const rank = (roles: readonly string[]) => Math.max(...roles.map((r) => ROLE_ORDER.indexOf(r as UserRole)));
const top = (roles: readonly string[]): UserRole => ROLE_ORDER[rank(roles)] ?? 'agent';
const CONTROLS: Record<string, readonly string[]> = { superuser: ['admin'], admin: ['supervisor'], supervisor: ['agent'] };
const CREATES: Record<string, string> = { superuser: 'admin', admin: 'supervisor', supervisor: 'agent' };
const FAKE_CODE = 'ABCD-2345-EFGH-JK67';

const seedTeams = (): Team[] => [{ id: '1', name: 'North' }, { id: '2', name: 'South' }];
const seedPeople = (): Person[] => {
  const now = Date.now();
  const p = (id: string, staff: string, name: string, roles: UserRole[], status: Status, day: number, team: string | null, expires: number | null = null): Person => ({
    id, staff_id: staff, name, roles, status, created_at: `2026-11-${String(day).padStart(2, '0')}T09:00:00Z`, invite_expires_at: expires === null ? null : iso(now + expires), team,
  });
  return [
    p('1', 'su-0001', 'su-0001', ['superuser'], 'active', 1, null),
    p('2', 'adm-0001', 'demo-agent-1', ['admin', 'supervisor'], 'active', 2, null),
    p('3', 'adm-0002', 'demo-agent-2', ['admin'], 'invited', 12, null, 23 * HOUR),
    p('4', 'adm-0005', 'demo-admin', ['admin', 'supervisor'], 'active', 1, null),
    p('5', 'sup-0001', 'demo-agent-3', ['supervisor'], 'active', 3, '1'),
    p('6', 'sup-0002', 'demo-agent-4', ['supervisor', 'agent'], 'invited', 12, '1', 23 * HOUR),
    p('7', 'sup-0003', 'demo-agent-5', ['supervisor'], 'invited', 1, null, -2 * HOUR),
    p('8', 'agt-0007', 'demo-agent-6', ['agent'], 'active', 4, '1'),
    p('9', 'agt-0009', 'demo-agent-7', ['agent'], 'disabled', 2, '1'),
    p('10', 'agt-0010', 'demo-agent-8', ['agent'], 'active', 5, '2'),
    p('11', 'agt-0011', 'demo-agent-9', ['agent'], 'invited', 12, '1', 5 * HOUR),
  ];
};

let people = seedPeople();
let teams = seedTeams();
let viewerOverride: 'superuser' | undefined;
let nextId = 100;

export function resetUsersFixtures(): void {
  people = seedPeople();
  teams = seedTeams();
  viewerOverride = undefined;
  nextId = 100;
}

/** Adds a second active superuser (staff id su-0002), so the last-superuser rule can be tested both ways. */
export function addUsersFixtureSuperuser(): void {
  people = [...people, { id: '90', staff_id: 'su-0002', name: 'su-0002', roles: ['superuser'], status: 'active', created_at: '2026-11-01T09:00:00Z', invite_expires_at: null, team: null }];
}

/** Shows the superuser's view (admins listed with buttons). The fake /api/me still says admin: the SPA's Role type has no superuser. */
export function setUsersFixtureViewer(viewer: 'superuser' | undefined): void {
  viewerOverride = viewer;
}

interface Viewer { readonly staff: string; readonly role: 'superuser' | 'admin' | 'supervisor' | 'agent'; readonly permissions: readonly string[] }
function viewer(): Viewer {
  const fromUrl = typeof window === 'undefined' ? null : new URLSearchParams(window.location.search).get('viewer');
  if (viewerOverride === 'superuser' || fromUrl === 'superuser') return { staff: 'su-0001', role: 'superuser', permissions: ['users.read', 'users.create', 'users.disable', 'users.reset', 'users.manage'] };
  const key = getFixtureUser();
  if (key === 'admin' || key === 'admin+supervisor') return { staff: 'adm-0005', role: 'admin', permissions: ['users.read', 'users.create', 'users.disable', 'users.reset', 'users.manage', 'teams.manage', 'teams.assign'] };
  if (key === 'supervisor' || key === 'agent+supervisor') return { staff: 'sup-0001', role: 'supervisor', permissions: ['users.read', 'users.create', 'users.disable', 'users.reset', 'teams.assign'] };
  return { staff: 'agt-0007', role: 'agent', permissions: [] };
}

const json = (status: number, body?: unknown) => new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const fail = (status: number, code: string, message: string) => json(status, { error: { code, message, ref: 'e-7f31c2' } });
const teamOf = (id: string | null) => teams.find((t) => t.id === id) ?? null;

function wire(p: Person, v: Viewer) {
  const controlled = (CONTROLS[v.role] ?? []).includes(top(p.roles)) && p.staff_id !== v.staff;
  const can = !controlled ? [] : p.status === 'disabled' ? ['enable', 'reset_password'] : ['disable', 'reset_password'];
  return {
    id: p.id, staff_id: p.staff_id, name: p.name, role: top(p.roles), roles: p.roles, status: p.status, disabled: p.status === 'disabled', must_change_password: p.status === 'invited',
    created_at: p.created_at, invite_expires_at: p.invite_expires_at, team: teamOf(p.team), can,
  };
}
const mine = (v: Viewer) => people.find((p) => p.staff_id === v.staff);
const visible = (p: Person, v: Viewer) => v.role === 'superuser' || (v.role === 'admin' && top(p.roles) === 'supervisor') || v.role === 'agent' || v.role === 'supervisor' && (top(p.roles) === 'agent' && p.team !== null && p.team === mine(v)?.team);
const controls = (v: Viewer, p: Person) => (CONTROLS[v.role] ?? []).includes(top(p.roles));
const invite = () => ({ code: FAKE_CODE, expires_at: iso(Date.now() + 24 * HOUR) });

function answer(req: TransportRequest, v: Viewer): Response | undefined {
  const url = new URL(req.url, 'http://x');
  const path = url.pathname;
  const body = (req.body === undefined ? {} : JSON.parse(req.body)) as Record<string, unknown>;
  const need = (permission: string) => (v.permissions.includes(permission) ? undefined : fail(403, 'forbidden', 'You are not allowed to do this.'));
  const target = (staff: string) => {
    const found = people.find((p) => p.id === staff);
    return found !== undefined && visible(found, v) ? found : undefined;
  };

  if (req.method === 'GET' && path === '/api/users') {
    return need('users.read') ?? json(200, { items: req.scenario === 'empty' ? [] : people.filter((p) => visible(p, v)).map((p) => wire(p, v)), next: null });
  }
  if (req.method === 'GET' && path === '/api/teams') return need('teams.assign') ?? json(200, { items: v.role === 'supervisor' ? teams.filter((t) => t.id === mine(v)?.team) : teams, next: null });
  if (req.method === 'POST' && path === '/api/teams') {
    const denied = need('teams.manage');
    if (denied) return denied;
    const name = typeof body['name'] === 'string' ? body['name'].trim().replace(/\s+/g, ' ') : '';
    if (!/^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$/.test(name)) return fail(400, 'invalid_name', 'Invalid name.');
    if (teams.some((t) => t.name === name)) return fail(409, 'name_taken', 'That name is taken.');
    const made = { id: String(nextId++), name };
    teams = [...teams, made];
    return json(201, { team: made });
  }
  if (req.method === 'POST' && path === '/api/users') {
    const denied = need('users.create');
    if (denied) return denied;
    const roles = Array.isArray(body['roles']) ? (body['roles'] as string[]) : [];
    if (roles.length === 0 || roles.some((r) => !ROLE_ORDER.includes(r as UserRole))) return fail(400, 'invalid_role', 'That role is not valid.');
    if (CREATES[v.role] !== top(roles)) return fail(403, 'forbidden', 'You are not allowed to do this.');
    const name = typeof body['name'] === 'string' ? body['name'] : '';
    if (!/^[a-z0-9._-]{3,32}$/.test(name)) return fail(400, 'invalid_name', 'Invalid name.');
    if (people.some((p) => p.name === name)) return fail(409, 'name_taken', 'That name is taken.');
    const made: Person = {
      id: String(nextId), staff_id: `${top(roles).slice(0, 3)}-${String(9000 + nextId++)}`, name, roles: roles as UserRole[], status: 'invited',
      created_at: iso(Date.now()), invite_expires_at: invite().expires_at, team: v.role === 'supervisor' && top(roles) === 'agent' ? (mine(v)?.team ?? null) : null,
    };
    people = [...people, made];
    return json(201, { user: wire(made, v), invite: invite() });
  }
  const action = /^\/api\/users\/([^/]+)\/(disable|enable|reset-password|roles|team)$/.exec(path);
  if (req.method === 'POST' && action) {
    const [, id = '', verb = ''] = action;
    const denied = need(verb === 'roles' ? 'users.create' : verb === 'team' ? 'teams.assign' : verb === 'reset-password' ? 'users.reset' : 'users.disable');
    if (denied) return denied;
    const p = target(decodeURIComponent(id));
    if (!p) return fail(404, 'not_found', 'Nothing was found here.');
    if (verb === 'disable' && p.staff_id === v.staff) return fail(409, 'cannot_disable_self', 'You cannot disable yourself.');
    if (verb === 'disable' && p.roles.includes('superuser') && p.status === 'active' && !people.some((o) => o !== p && o.roles.includes('superuser') && o.status === 'active')) return fail(409, 'last_superuser', 'This is the only active superuser.');
    if (!controls(v, p) || p.staff_id === v.staff) return fail(403, 'forbidden', 'You are not allowed to do this.');
    if (verb === 'disable') p.status = 'disabled';
    else if (verb === 'enable') p.status = 'active';
    else if (verb === 'reset-password') {
      p.status = 'invited';
      p.invite_expires_at = invite().expires_at;
      return json(200, { user: wire(p, v), invite: invite() });
    } else if (verb === 'roles') {
      const asked = Array.isArray(body['roles']) ? (body['roles'] as string[]) : [];
      const own = top(p.roles);
      const ok = asked.length > 0 && asked.every((r) => ROLE_ORDER.indexOf(r as UserRole) < ROLE_ORDER.indexOf(own) || p.roles.includes(r as UserRole) || r === own) && top(asked) === own;
      if (!ok) return fail(403, 'forbidden', 'You are not allowed to do this.');
      p.roles = [...asked].sort((a, b) => ROLE_ORDER.indexOf(a as UserRole) - ROLE_ORDER.indexOf(b as UserRole)) as UserRole[];
    } else {
      const wanted = body['team_id'];
      if (wanted !== null && !teams.some((t) => t.id === wanted)) return fail(404, 'not_found', 'Nothing was found here.');
      if (v.role === 'supervisor' && wanted !== null && wanted !== mine(v)?.team) return fail(404, 'not_found', 'Nothing was found here.');
      p.team = wanted as string | null;
    }
    return json(200, { user: wire(p, v) });
  }
  return undefined;
}

/** `base` answers everything this file does not. Scenarios (empty, error, forbidden, slow, hang) work as in the base. */
export function withUsersFixtures(base: Transport): Transport {
  return async (incoming) => {
    let req = incoming;
    const path = req.url.split('?')[0] ?? '';
    const v = viewer();
    if (path === '/api/me') {
      const res = await base(req);
      if (!res.ok) return res;
      const me = (await res.json()) as { permissions: string[]; nav: { id: string; path: string }[] };
      me.permissions = [...new Set([...me.permissions, ...v.permissions])];
      me.nav = me.nav.map((e) => (e.id === 'users' ? { ...e, path: '/users' } : e));
      return json(200, me);
    }
    if (!path.startsWith('/api/users') && !path.startsWith('/api/teams')) return base(req);
    // `?users=empty|error|forbidden` on the page URL picks a scenario for screenshots and demos.
    const asked = typeof window === 'undefined' ? null : new URLSearchParams(window.location.search).get('users');
    if (req.scenario === undefined && (asked === 'empty' || asked === 'error' || asked === 'forbidden')) req = { ...req, scenario: asked };
    if (req.scenario === 'hang') return base(req);
    if (req.scenario === 'slow') await new Promise((resolve) => setTimeout(resolve, fixtureLatency(true)));
    if (req.scenario === 'error') return fail(500, 'internal', 'Something went wrong.');
    if (req.scenario === 'forbidden') return fail(403, 'forbidden', 'Your role cannot do this.');
    if (req.scenario === 'unavailable') return fail(503, 'not_configured', 'The service is not configured.');
    return answer(req, v) ?? fail(404, 'not_found', 'Nothing was found here.');
  };
}
