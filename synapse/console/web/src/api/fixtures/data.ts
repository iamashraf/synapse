/**
 * Typed fake data. Fake by construction: invented names, ids and numbers from the reserved
 * fictional range, no real person, no real account, no secret.
 * Because every value is typed with the API types, a fixture that drifts from the schema fails typecheck.
 */
import type {
  Catalogue, CallList, CallSummary, FlowEdge, FlowGraph, FlowIssue, FlowLayout, FlowList, FlowNode, FlowState, FlowVersion, Line,
  Me, MyStats, NavEntry, QueueList, Team, Validation,
} from '../types';
import type { FixtureUserKey } from './control';

/** The build guard (scripts/check-dist.mjs) fails if this string reaches dist/. */
export const FIXTURE_DATA_MARKER = 'synapse-fixture-data-v1';

const FIXTURE_CSRF = `fixture-csrf-token:${FIXTURE_DATA_MARKER}`;

const settingsNav: NavEntry = { id: 'settings', label: 'Settings', group: 'Account', path: '/settings', icon: 'sliders' };
const statesNav: NavEntry = { id: 'states', label: 'Panel states', group: 'Tools', path: '/states', icon: 'layers' };

const flowsNav: NavEntry = { id: 'flows', label: 'Flows', group: 'Flows', path: '/flows', icon: 'branch' };
const linesNav: NavEntry = { id: 'lines', label: 'Lines', group: 'Flows', path: '/lines', icon: 'phone' };
const wallNav: NavEntry = { id: 'wall', label: 'Live wall', group: 'Work', path: '/wall', icon: 'activity' };

/** Permissions follow the contract's role table (slice-api-contract.md, "Permissions by role"). */
const supervisorPermissions = ['calls.read', 'calls.watch', 'flows.read', 'lines.read'];

export const fixtureUsers: Readonly<Record<FixtureUserKey, Me>> = {
  agent: {
    id: 'u-agent-1',
    name: 'Ava Agent',
    role: 'agent',
    permissions: ['calls.read'],
    nav: [{ id: 'desk', label: 'Agent desk', group: 'Work', path: '/desk', icon: 'headset' }, statesNav, settingsNav],
    csrf: FIXTURE_CSRF,
    liveUpdates: true,
  },
  supervisor: {
    id: 'u-sup-1',
    name: 'Sol Supervisor',
    role: 'supervisor',
    permissions: supervisorPermissions,
    nav: [wallNav, flowsNav, linesNav, statesNav, settingsNav],
    csrf: FIXTURE_CSRF,
    liveUpdates: true,
  },
  admin: {
    id: 'u-admin-1',
    name: 'Ari Admin',
    role: 'admin',
    permissions: [...supervisorPermissions, 'flows.draft', 'flows.publish', 'lines.bind'],
    nav: [wallNav, flowsNav, linesNav, statesNav, settingsNav],
    csrf: FIXTURE_CSRF,
    liveUpdates: true,
  },
};

/** A fixed "now" keeps screenshots and tests stable. Calls started a few minutes before it. */
export const FIXTURE_NOW = Date.UTC(2026, 10, 13, 14, 2, 11);
const minutes = (n: number) => n * 60_000;

export const fixtureCalls: readonly CallSummary[] = [
  { id: 'a210', caller: 'Caller 1001', line: 'Cards line', handler: { kind: 'ai', name: 'Lost-card AI' }, startedAt: FIXTURE_NOW - minutes(2), verification: 'level1', can: ['call.context'] },
  { id: '3f9a', caller: 'Caller 1002', line: 'Cards line', handler: { kind: 'human', name: 'Ava Agent' }, startedAt: FIXTURE_NOW - minutes(4), verification: 'level2', can: ['call.context', 'call.listen'] },
  { id: '7d61', caller: 'Caller 1003', line: 'Accounts line', handler: { kind: 'locked', name: 'Guard lock' }, startedAt: FIXTURE_NOW - minutes(3), verification: 'none', can: ['call.context'] },
  { id: 'b7c4', caller: 'Caller 1004', line: 'Payments line', handler: { kind: 'ai', name: 'Payments AI' }, startedAt: FIXTURE_NOW - minutes(1), verification: 'level1', can: [] },
];

export function callList(items: readonly CallSummary[]): CallList {
  return { items: [...items], asOf: FIXTURE_NOW };
}

export const fixtureStats: MyStats = { callsToday: 14, averageHandleSeconds: 312 };

export const fixtureQueues: QueueList = {
  queues: [
    { id: 'q-cards', name: 'Cards', waiting: 2 },
    { id: 'q-accounts', name: 'Accounts', waiting: 0 },
  ],
};

export const fixtureTeam: Team = {
  members: [
    { id: 'u-agent-1', name: 'Ava Agent', presence: 'ready' },
    { id: 'u-agent-2', name: 'Bo Agent', presence: 'on_call' },
    { id: 'u-agent-3', name: 'Cy Agent', presence: 'not_ready' },
  ],
};

export const fixtureCatalogue: Catalogue = {
  stepTypes: [
    { type: 'say', fields: [{ name: 'text', kind: 'text', required: true, max: 400 }], events: { fixed: ['done'], prefixes: [] } },
    {
      type: 'collect',
      fields: [
        { name: 'prompt', kind: 'text', required: true, max: 200 },
        { name: 'slot', kind: 'string', required: true },
        { name: 'attempts', kind: 'int', required: false, min: 1, max: 5 },
      ],
      events: { fixed: ['collected', 'failed'], prefixes: [] },
    },
    {
      type: 'agent',
      fields: [
        { name: 'agent', kind: 'choice', required: true, options: ['lost-card-agent', 'hours-agent'] },
        { name: 'goal', kind: 'text', required: false, max: 300 },
      ],
      events: { fixed: ['done', 'handoff'], prefixes: ['intent:'] },
    },
    { type: 'confirm', fields: [{ name: 'prompt', kind: 'text', required: true, max: 200 }], events: { fixed: ['yes', 'no'], prefixes: [] } },
    {
      type: 'action',
      fields: [{ name: 'tool', kind: 'choice', required: true, options: ['block_card', 'order_replacement', 'read_card_status'] }],
      events: { fixed: ['ok', 'failed'], prefixes: [] },
    },
    { type: 'end', fields: [{ name: 'outcome', kind: 'choice', required: true, options: ['resolved', 'abandoned'] }], events: { fixed: [], prefixes: [] } },
    {
      type: 'escalate',
      fields: [{ name: 'queue', kind: 'choice', required: true, options: ['cards', 'accounts'] }, { name: 'reason', kind: 'text', required: false, max: 200 }],
      events: { fixed: [], prefixes: [] },
    },
  ],
  agents: [
    { id: 'lost-card-agent', label: 'Lost-card agent', tools: ['block_card', 'order_replacement', 'read_card_status'], promptVersion: 'p-2026-11-01' },
    { id: 'hours-agent', label: 'Branch-hours agent', tools: [], promptVersion: 'p-2026-10-20' },
  ],
  tools: [
    { name: 'block_card', label: 'Block card', stateChanging: true },
    { name: 'order_replacement', label: 'Order replacement', stateChanging: true },
    { name: 'read_card_status', label: 'Read card status', stateChanging: false },
  ],
  lines: [
    { id: 'please-hold', kind: 'fixed', label: 'Please hold' },
    { id: 'sorry-again', kind: 'fixed', label: 'Sorry, say that again' },
    { id: 'card-blocked', kind: 'built', label: 'Card blocked', text: 'Your card ending {last4} is now blocked.' },
  ],
  limits: { max_nodes: 60, max_edges: 120, max_text_length: 400, max_steps_per_call: 40 },
};

const node = (id: string, type: string, rest: Record<string, FlowNode[string]> = {}): FlowNode => ({ ...rest, id, type });
const edge = (from: string, event: string, to: string, line?: string): FlowEdge => ({ from, event, to, ...(line === undefined ? {} : { line }) });

/** The 8-step lost-card flow. `greeting` lets a later version differ. */
function cardLostGraph(greeting: string): FlowGraph {
  return {
    schema: 'synapse.flow/1',
    flow: 'card-lost',
    description: 'Block a lost card and order a replacement.',
    start: 'greet',
    nodes: [
      node('greet', 'say', { text: greeting }),
      node('ask_card', 'collect', { prompt: 'Which card did you lose?', slot: 'card', attempts: 3 }),
      node('assist', 'agent', { agent: 'lost-card-agent', goal: 'Confirm the caller wants the card blocked.' }),
      node('confirm_block', 'confirm', { prompt: 'Shall I block it now?' }),
      node('block', 'action', { tool: 'block_card' }),
      node('blocked', 'say', { text: 'Your card is blocked.' }),
      node('finish', 'end', { outcome: 'resolved' }),
      node('handoff', 'escalate', { queue: 'cards', reason: 'Caller could not be helped.' }),
    ],
    edges: [
      edge('greet', 'done', 'ask_card'),
      edge('ask_card', 'collected', 'assist'),
      edge('ask_card', 'failed', 'handoff', 'sorry-again'),
      edge('assist', 'done', 'confirm_block', 'please-hold'),
      edge('assist', 'handoff', 'handoff'),
      edge('confirm_block', 'yes', 'block'),
      edge('confirm_block', 'no', 'finish'),
      edge('block', 'ok', 'blocked', 'card-blocked'),
      edge('block', 'failed', 'handoff'),
      edge('blocked', 'done', 'finish'),
    ],
  };
}

/** A deterministic 40-step chain, to test the canvas with a long flow. */
export function longGraph(): FlowGraph {
  const id = (n: number) => `step_${String(n).padStart(2, '0')}`;
  const steps = Array.from({ length: 39 }, (_, i) => i + 1);
  return {
    schema: 'synapse.flow/1',
    flow: 'branch-hours',
    description: 'Branch opening hours, with a long question chain.',
    start: id(1),
    nodes: [
      ...steps.map((n) => (n % 2 === 1 ? node(id(n), 'say', { text: `Hours question ${String(n)}.` }) : node(id(n), 'collect', { prompt: `Which branch (${String(n)})?`, slot: `branch_${String(n)}` }))),
      node(id(40), 'end', { outcome: 'resolved' }),
    ],
    edges: steps.flatMap((n) =>
      n % 2 === 1 ? [edge(id(n), 'done', id(n + 1))] : [edge(id(n), 'collected', id(n + 1)), edge(id(n), 'failed', id(40))],
    ),
  };
}

function disputeGraph(): FlowGraph {
  return {
    schema: 'synapse.flow/1',
    flow: 'dispute-intake',
    description: 'Take the first details of a card dispute.',
    start: 'hello',
    nodes: [node('hello', 'say', { text: 'Tell me about the charge.' }), node('finish', 'end', { outcome: 'resolved' })],
    edges: [edge('hello', 'done', 'finish')],
  };
}

const T = (day: number, hour = 9) => `2026-11-${String(day).padStart(2, '0')}T${String(hour).padStart(2, '0')}:00:00Z`;

/** A sha that contains "refuse" makes publish and bind answer 409 (see the transport). */
const REFUSE_SHA = 'refuse'.padEnd(64, '0');
const fakeSha = (seed: string) => Array.from(seed + '-fixture').map((c) => c.charCodeAt(0).toString(16)).join('').padEnd(64, '0').slice(0, 64);

// Left to right, one layer per 260: every edge points forward, branches spread by 110.
const cardLostLayout: NonNullable<FlowLayout> = {
  greet: { x: 0, y: 0 }, ask_card: { x: 260, y: 0 }, assist: { x: 520, y: 0 }, confirm_block: { x: 780, y: 0 },
  block: { x: 1040, y: 0 }, blocked: { x: 1300, y: 0 }, handoff: { x: 1300, y: 110 }, finish: { x: 1560, y: 0 },
};

interface Stored {
  readonly version: string;
  readonly state: FlowState;
  readonly sha256: string;
  readonly createdAt: string;
  readonly by: string;
  readonly graph: FlowGraph;
  readonly layout: FlowLayout;
}

const stored = (version: string, state: FlowState, sha: string, createdAt: string, graph: FlowGraph, layout: FlowLayout): Stored => ({
  version, state, sha256: sha, createdAt, by: 'Ari Admin', graph, layout,
});

const fixtureFlows: Readonly<Record<string, { readonly description: string; readonly versions: readonly Stored[] }>> = {
  'card-lost': {
    description: 'Block a lost card and order a replacement.',
    versions: [
      stored('v001', 'retired', fakeSha('card-lost-v001'), T(3), cardLostGraph('Hello, this is the cards line.'), cardLostLayout),
      stored('v002', 'active', fakeSha('card-lost-v002'), T(8), cardLostGraph('Hello, you have reached the cards line.'), cardLostLayout),
      stored('v003', 'candidate', fakeSha('card-lost-v003'), T(12), cardLostGraph('Hi, this is the cards line. How can I help?'), null),
    ],
  },
  'branch-hours': {
    description: 'Branch opening hours.',
    versions: [stored('v001', 'candidate', fakeSha('branch-hours-v001'), T(11), longGraph(), null)],
  },
  'dispute-intake': {
    description: 'First details of a card dispute.',
    versions: [
      stored('v001', 'rejected', fakeSha('dispute-intake-v001'), T(5), disputeGraph(), null),
      stored('v002', 'candidate', REFUSE_SHA, T(10), disputeGraph(), null),
    ],
  },
};

export const fixtureFlowNames = Object.keys(fixtureFlows);

export const fixtureFlowList: FlowList = {
  items: Object.entries(fixtureFlows).map(([name, flow]) => ({
    name,
    description: flow.description,
    active: flow.versions.find((v) => v.state === 'active')?.version ?? null,
    versions: flow.versions.map(({ version, state, sha256, createdAt, by }) => ({ version, state, sha256, createdAt, by })),
    can: ['flows.read'],
  })),
  next: null,
};

export function fixtureGraph(name: string, version?: string): FlowGraph {
  const versions = fixtureFlows[name]?.versions ?? [];
  const found = (version === undefined ? versions[versions.length - 1] : versions.find((v) => v.version === version));
  if (!found) throw new Error(`no fixture flow ${name}`);
  return found.graph;
}

export function fixtureFlowVersion(name: string, version: string): FlowVersion | undefined {
  const found = fixtureFlows[name]?.versions.find((v) => v.version === version);
  if (!found) return undefined;
  return { name, version, state: found.state, sha256: found.sha256, graph: found.graph, layout: found.layout, can: ['flows.read'] };
}

/** Next version name for a draft, and the latest one a draft must be based on. */
export function fixtureLatest(name: string): { readonly version: string; readonly sha256: string } | undefined {
  const last = fixtureFlows[name]?.versions.at(-1);
  return last && { version: last.version, sha256: last.sha256 };
}

/**
 * The fixture rules: an `action` step without `tool` is an error on the step; an edge whose event
 * the source type does not offer is an error on the edge; a step nothing reaches is a warning.
 */
export function fixtureValidate(graph: FlowGraph): Validation {
  const issues: FlowIssue[] = [];
  const types = new Map(fixtureCatalogue.stepTypes.map((t) => [t.type, t]));
  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  for (const n of graph.nodes) {
    if (n.type === 'action' && n['tool'] === undefined) {
      issues.push({ code: 'missing_field', severity: 'error', step: n.id, message: `Step ${n.id} needs a tool.` });
    }
  }
  let covered = 0;
  for (const e of graph.edges) {
    const source = byId.get(e.from);
    const events = source && types.get(source.type)?.events;
    if (events && (events.fixed.includes(e.event) || events.prefixes.some((p) => e.event.startsWith(p)))) covered += 1;
    else issues.push({ code: 'unknown_event', severity: 'error', step: e.from, event: e.event, message: `Step ${e.from} has no event "${e.event}".` });
  }
  const reached = new Set([graph.start]);
  for (let grew = true; grew; ) {
    grew = false;
    for (const e of graph.edges) if (reached.has(e.from) && !reached.has(e.to)) { reached.add(e.to); grew = true; }
  }
  for (const n of graph.nodes) {
    if (!reached.has(n.id)) issues.push({ code: 'unreachable_step', severity: 'warning', step: n.id, message: `Step ${n.id} is not reached from the start.` });
  }
  return { ok: !issues.some((i) => i.severity === 'error'), issues, coverage: { edges: graph.edges.length, covered } };
}

export const fixtureLines: readonly Line[] = [
  { id: 'main', label: 'Main line', number: '+1 555 0100', flow: 'card-lost', version: 'v002', testOnly: false, boundAt: T(8, 10), by: 'Ari Admin', can: ['lines.read'] },
  { id: 'test-line', label: 'Test line', number: '+1 555 0101', flow: 'card-lost', version: 'v003', testOnly: true, boundAt: T(12, 11), by: 'Ari Admin', can: ['lines.read'] },
  { id: 'branch', label: 'Branch line', number: '+1 555 0102', flow: 'branch-hours', version: 'v001', testOnly: false, boundAt: T(11, 15), by: 'Ari Admin', can: ['lines.read'] },
];
