// Pure pieces for the flow demos 04-13 (no playwright, no network): the fixed starter graph of demo_studio_flow,
// the end state each editing demo reaches, a shape check, and the pick of a rollback version. Tested by e2e/tests/demo-flows-graph.test.mjs.
export const FLOW = 'demo_studio_flow';

const agent = (id, name, tools) => ({ id, type: 'agent', agent: name, tools, max_turns: 200, timeout_s: 1800 });
const edge = (from, event, to, line) => ({ from, event, to, ...(line ? { line } : {}) });

// A small lost-card flow: front agent (general_help), the lost_card agent, a confirm and a freeze action, a hand-off to a person, one end.
// It is seeded by API (the console has no New draft yet). Steps added in the editor get ids like say_1 since fc209b5c; before that they were say-1, which the server refuses.
export const STARTER = {
  schema: 1,
  flow: FLOW,
  description: 'Throwaway flow for the narrated studio demos. Not bound to a phone number unless a demo does it.',
  start: 'help',
  nodes: [
    agent('help', 'general_help', ['search_knowledge']),
    agent('card', 'lost_card', ['list_cards', 'request_freeze']),
    { id: 'freeze_confirm', type: 'confirm', action: 'request_freeze', timeout_s: 120 },
    { id: 'freeze', type: 'action', action: 'freeze_card', timeout_s: 30 },
    { id: 'human', type: 'escalate', queue: 'general' },
    { id: 'bye', type: 'end' },
  ],
  edges: [
    edge('help', 'timeout', 'bye'), edge('help', 'max_turns', 'bye'), edge('help', 'handoff_lost_card', 'card', 'TRANSFER_LINE'),
    edge('card', 'handoff_general_help', 'help', 'BACK_AT_MENU'), edge('card', 'confirm_request_freeze', 'freeze_confirm', 'READBACK'),
    edge('card', 'handoff_human', 'human'), edge('card', 'timeout', 'bye'), edge('card', 'max_turns', 'bye'),
    edge('freeze_confirm', 'yes', 'freeze'), edge('freeze_confirm', 'no', 'card', 'FREEZE_NOT_CONFIRMED'),
    edge('freeze_confirm', 'unclear', 'card', 'FREEZE_NOT_CONFIRMED'), edge('freeze_confirm', 'failed', 'card', 'FREEZE_FAILED'),
    edge('freeze_confirm', 'timeout', 'card', 'FREEZE_NOT_CONFIRMED'),
    edge('freeze', 'ok', 'card', 'FROZEN_LINE'), edge('freeze', 'refused', 'card', 'FREEZE_FAILED'), edge('freeze', 'error', 'card', 'FREEZE_UNKNOWN'),
  ],
};

const clone = (g) => JSON.parse(JSON.stringify(g));

// j7: its own throwaway flow, never a demo_* flow. Seeded by API (the console's New draft button is disabled), then the take adds the
// Hand to a person step on camera and points the AI step's timeout at it.
export const J7_FLOW = 'j7_help_line';
export const J7_STARTER = {
  schema: 1,
  flow: J7_FLOW,
  description: 'Throwaway flow for demo j7 (Build and publish a flow). Bound to a phone number only during a take.',
  start: 'help',
  nodes: [agent('help', 'general_help', ['search_knowledge']), { id: 'bye', type: 'end' }],
  edges: [edge('help', 'timeout', 'bye'), edge('help', 'max_turns', 'bye')],
};
// The id the editor gives the first added Hand to a person step (`${type}_${n}`, synapse/console/web/src/features/flows/editor/state.ts).
export const J7_ADDED = 'escalate_1';
export function j7EndState() {
  const g = clone(J7_STARTER);
  g.nodes.push({ id: J7_ADDED, type: 'escalate', queue: 'general' });
  g.edges.find((e) => e.from === 'help' && e.event === 'timeout').to = J7_ADDED;
  return g;
}

// What the UI edit of each editing demo produces from STARTER. Used to prove offline that the saved draft is valid, and to check the saved result.
export function endState(demo) {
  const g = clone(STARTER);
  if (demo === '05') {
    Object.assign(g.nodes.find((n) => n.id === 'help'), { entry_line: 'GREETING', max_turns: 50 });
  } else if (demo === '06') {
    g.edges.find((e) => e.from === 'freeze_confirm' && e.event === 'unclear').line = 'FREEZE_ASK_AGAIN';
  } else if (demo === '07') {
    g.edges = g.edges.filter((e) => !(e.from === 'help' && e.event === 'timeout')).concat(edge('help', 'timeout', 'human'));
  } else throw new Error(`no end state for demo ${demo}`);
  return g;
}

// A comparable form: ids, types, the fields the demos touch, and every edge with its line. Order does not matter.
export function shape(graph) {
  const nodes = graph.nodes.map((n) => [n.id, n.type, n.agent ?? n.action ?? n.queue ?? n.line ?? '', n.timeout_s ?? '', n.max_turns ?? '', n.entry_line ?? '', [...(n.tools ?? [])].sort().join(',')].join('|')).sort();
  const edges = graph.edges.map((e) => [e.from, e.event, e.to, e.line ?? ''].join('|')).sort();
  return JSON.stringify({ start: graph.start, nodes, edges });
}
export const sameShape = (a, b) => shape(a) === shape(b);

// The newest older version than `current` that a phone number may be bound to (active or retired): a rollback target, or null.
export function pickRollback(versions, current) {
  const n = (v) => Number(v.slice(1));
  const ok = versions.filter((v) => v.version !== current && ['active', 'retired'].includes(v.state)).map((v) => v.version).sort((a, b) => n(a) - n(b));
  return [...ok].reverse().find((v) => n(v) < n(current)) ?? null;
}

// The flow to show in demos 04 and 09: one with at least two versions, the most versions first. The demo_ flows are left out: they grow with every take.
export const pickFlowWithVersions = (items, min = 2) => [...items].filter((f) => !f.name.startsWith('demo_') && f.versions.length >= min).sort((a, b) => b.versions.length - a.versions.length)[0];
