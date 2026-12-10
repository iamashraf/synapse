import { routeLayer } from '@/api/fixtures/layer';
import { ApiError } from '@/api';
import type { FixtureLayer, TransportRequest } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';

export type ToolsScenario = 'ok' | 'empty' | 'error' | 'slow' | 'forbidden';
interface FixtureTool {
  name: string; title: string; connector: string | null; state: string; builtin: boolean;
  kind: string | null; side_effect: string | null; breaker: string | null;
}

const C = { kind: 'connector', side_effect: 'read' } as const;
const seed = (): FixtureTool[] => [
  { name: 'order_status', title: 'Order status', connector: 'orders_api', state: 'draft', builtin: false, ...C, breaker: 'closed' },
  { name: 'refund_lookup', title: 'Refund lookup', connector: 'orders_api', state: 'approved', builtin: false, ...C, breaker: 'unknown' },
  { name: 'loyalty_points', title: 'Loyalty points', connector: 'loyalty_api', state: 'canary', builtin: false, ...C, breaker: 'open' },
  { name: 'store_hours', title: 'Store hours', connector: null, state: 'active', builtin: false, ...C, breaker: 'closed' },
  { name: 'branch_hours', title: 'Branch hours', connector: null, state: 'draft', builtin: false, ...C, breaker: 'half_open' },
];
const builtins = (): FixtureTool[] => [{ name: 'lookup_card', title: 'Look up card', connector: null, state: 'active', builtin: true, kind: 'lookup', side_effect: 'read', breaker: null }];
const seedMcp = () => ({ status: 'ok', items: [
  { name: 'sample', host: 'mcp-sample:8823', reachable: true, tools: [
    { name: 'rate', description: 'Exchange rate of a currency in USD.' }, { name: 'branch_hours', description: 'Opening hours of a branch.' }] },
  { name: 'fx', host: 'fx.example.com', reachable: false, tools: [] },
] });
const CONNECTORS =[{ id: 'orders_api', host: 'orders.example.com', port: 443 }, { id: 'loyalty_api', host: 'loyalty.example.com', port: 443 }];

/** Tests and dev tools choose the state here. `calls` lists "METHOD path" for every request that is not a plain read. */
export const fixtureControl: {
  scenario: ToolsScenario; tools: FixtureTool[]; calls: string[]; refuseTransition: number | null; refuseGround: number | null; permissions: string[] | null;
  canary: Record<string, { share: number; calls: string[] }>; audit: Record<string, object[]>; bodies: unknown[];
  refuseCanary: number | null; canaryReadStatus: number | null; auditStatus: number | null;
  /** The checklist gaps a step is refused with (422). */
  checklist: string[] | null;
  mcp: { status: string; items: object[] };
} = {
  scenario: 'ok', tools: seed(), calls: [], refuseTransition: null, refuseGround: null, permissions: null,
  canary: {}, audit: {}, bodies: [], refuseCanary: null, canaryReadStatus: null, auditStatus: null, checklist: null, mcp: seedMcp(),
};
export function resetToolsFixture(): void {
  Object.assign(fixtureControl, {
    scenario: 'ok', tools: seed(), calls: [], refuseTransition: null, refuseGround: null, permissions: null,
    canary: {}, audit: {}, bodies: [], refuseCanary: null, canaryReadStatus: null, auditStatus: null, checklist: null, mcp: seedMcp(),
  });
}

const fail = (status: number, code: string) => new ApiError('http', `fixture ${String(status)}`, status, code, 'e-fixture');
const ORDER = ['draft', 'approved', 'canary', 'active'];
const TO: Record<string, string> = { approve: 'approved', canary: 'canary', activate: 'active' };
const note = (r: TransportRequest, url: string) => { fixtureControl.calls.push(`${r.method} ${url}`); };

async function gate() {
  const { scenario } = fixtureControl;
  await new Promise((done) => setTimeout(done, scenario === 'slow' ? 1500 : 10));
  if (scenario === 'forbidden') throw fail(403, 'forbidden');
  if (scenario === 'error') throw fail(503, 'unavailable');
}

const routes = routeLayer([
  { method: 'GET', path: /^\/api\/tools$/, make: async () => {
    await gate();
    return { items: fixtureControl.scenario === 'empty' ? builtins() : [...builtins(), ...fixtureControl.tools] };
  } },
  { method: 'GET', path: /^\/api\/tools\/([a-z_0-9]+)\/canary$/, make: async (_r, m) => {
    await gate();
    if (fixtureControl.canaryReadStatus) throw fail(fixtureControl.canaryReadStatus, 'unavailable');
    return fixtureControl.canary[m[1] ?? ''] ?? { share: 0, calls: [] };
  } },
  { method: 'PUT', path: /^\/api\/tools\/([a-z_0-9]+)\/canary$/, make: (r, m) => {
    note(r, m[0]);
    if (fixtureControl.refuseCanary) throw fail(fixtureControl.refuseCanary, 'refused');
    const body = JSON.parse(typeof r.body === 'string' ? r.body : '{}') as { share: number; calls: string[] };
    fixtureControl.bodies.push(body);
    fixtureControl.canary[m[1] ?? ''] = body;
    return body;
  } },
  { method: 'GET', path: /^\/api\/tools\/([a-z_0-9]+)\/audit$/, make: async (_r, m) => {
    await gate();
    if (fixtureControl.auditStatus) throw fail(fixtureControl.auditStatus, 'refused');
    const items = fixtureControl.audit[m[1] ?? ''] ?? [];
    return { items, total: items.length, limit: 50, offset: 0 };
  } },
  { method: 'GET', path: /^\/api\/connectors$/, make: async () => { await gate(); return { items: CONNECTORS }; } },
  { method: 'GET', path: /^\/api\/mcp\/servers$/, make: async () => { await gate(); return fixtureControl.mcp; } },
  // the studio's block list as the Tools screen reads it: one MCP tool and one built-in tool (left out of the list)
  { method: 'GET', path: /^\/api\/studio\/blocks$/, make: () => ({ next: null, items: [
    { kind: 'tool', name: 'branch_hours', title: 'Branch opening hours', draft_rev: null, latest: { version: 'v001', state: 'active' }, test: null,
      live: { version: 'v001', sha256: 'a'.repeat(64), disabled: false, regate: false }, gate: 'passed', backend: 'mcp' },
    { kind: 'tool', name: 'list_cards', title: 'List cards', draft_rev: null, latest: { version: 'v001', state: 'active' }, test: null,
      live: { version: 'v001', sha256: 'b'.repeat(64), disabled: false, regate: false }, gate: 'passed', backend: 'builtin' },
  ] }) },
  { method: 'POST', path: /^\/api\/tools\/([a-z_0-9]+)\/(approve|canary|activate)$/, make: (r, m) => {
    note(r, m[0]);
    if (fixtureControl.checklist) throw new ApiError('http', 'fixture 422', 422, 'tool_checklist_failed', 'e-fixture', { problems: fixtureControl.checklist });
    if (fixtureControl.refuseTransition) throw fail(fixtureControl.refuseTransition, 'forbidden');
    const t = fixtureControl.tools.find((x) => x.name === m[1]);
    const to = TO[m[2] ?? ''] ?? '';
    if (!t) throw fail(404, 'not_found');
    if (ORDER.indexOf(t.state) + 1 !== ORDER.indexOf(to)) throw fail(409, 'illegal_transition');
    t.state = to;
    return { name: t.name, state: to };
  } },
  { method: 'POST', path: /^\/api\/connectors$/, make: (r) => { note(r, '/api/connectors'); throw fail(403, 'egress_owner_only'); } },
  { method: 'POST', path: /^\/api\/ground-check$/, make: (r) => {
    note(r, '/api/ground-check');
    if (fixtureControl.refuseGround) throw fail(fixtureControl.refuseGround, 'internal');
    const body = JSON.parse(typeof r.body === 'string' ? r.body : '{}') as { name: string; policy_text: string };
    const reasons = body.policy_text.split('\n').map((l) => l.trim()).filter((l) => l === `deny tool ${body.name}`)
      .map((line) => ({ code: 'denied_tool', subject: body.name, line }));
    return { ok: reasons.length === 0, reasons };
  } },
]);

/** `permissions` replaces the signed-in user's list in /api/me, to try a role the fixtures do not have. */
export const toolsLayer: FixtureLayer = async (r) => {
  if (r.method === 'GET' && r.url.split('?')[0] === '/api/me' && fixtureControl.permissions) {
    const me = (await (await fixtureTransport(r)).json()) as object;
    return new Response(JSON.stringify({ ...me, permissions: fixtureControl.permissions }), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }
  return routes(r);
};
