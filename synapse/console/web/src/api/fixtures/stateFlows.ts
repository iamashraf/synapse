import type { FlowGraph, FlowIssue } from '../types';

/** Schema-2 fixture flows: typed state, set on a connection, routes, and a call step to a published flow. */
export const disputeLineV1: FlowGraph = {
  schema: 2,
  flow: 'dispute_line',
  description: 'Card disputes, called from other flows.',
  start: 'intake',
  state: {
    card_kind: { type: 'enum', values: ['debit', 'credit'], default: 'debit', reducer: 'last' },
    tries: { type: 'str', default: 'none', reducer: 'last' },
  },
  nodes: [
    { id: 'intake', type: 'say', text: 'Tell me about the payment you do not recognise.' },
    { id: 'bye', type: 'end', outcome: 'resolved' },
  ],
  edges: [{ from: 'intake', event: 'done', to: 'bye' }],
};

export const cardStateV1: FlowGraph = {
  schema: 2,
  flow: 'card_state',
  description: 'Lost card with flow state: routes on what the caller said, then hands disputes on.',
  start: 'freeze_confirm',
  state: {
    card_kind: { type: 'enum', values: ['debit', 'credit'], default: 'debit', reducer: 'last' },
    asked_twice: { type: 'bool', default: false, reducer: 'latch' },
    tries: { type: 'int', default: 0, reducer: 'add' },
  },
  nodes: [
    { id: 'freeze_confirm', type: 'confirm', prompt: 'Shall I freeze the card?', set: { no: { asked_twice: true } } },
    {
      id: 'lost_card',
      type: 'agent',
      agent: 'lost-card-agent',
      tools: ['block_card', 'read_card_status'],
      set: { timeout: { tries: 1 } },
      when: { timeout: [{ key: 'asked_twice', to: 'human' }, { key: 'card_kind', eq: 'credit', to: 'handover' }] },
    },
    { id: 'handover', type: 'call', flow: 'dispute_line', carry: ['card_kind', 'tries'] },
    { id: 'human', type: 'escalate', queue: 'cards' },
    { id: 'bye', type: 'end', outcome: 'resolved' },
  ],
  edges: [
    { from: 'freeze_confirm', event: 'yes', to: 'lost_card' },
    { from: 'freeze_confirm', event: 'no', to: 'lost_card' },
    { from: 'lost_card', event: 'timeout', to: 'bye' },
    { from: 'lost_card', event: 'done', to: 'bye' },
    { from: 'handover', event: 'error', to: 'human' },
  ],
};

const SYSTEM_KEYS = new Set(['connector_calls', 'ended', 'ended_reason', 'event', 'fault', 'faults', 'guard_escalated', 'guard_locked', 'phase', 'seq', 'step', 'tier', 'verified']);
interface Var { readonly type?: unknown; readonly values?: unknown }
interface Rt { readonly key: string; readonly eq?: string | number | boolean; readonly to: string }

/** True when the graph uses a schema-2 field, as synapse/flow/model.py graph_only. */
export const fixtureGraphOnly = (graph: FlowGraph): boolean =>
  graph.state !== undefined || graph.nodes.some((n) => n.type === 'call' || n['set'] !== undefined || n['when'] !== undefined);

/** A few of the server's schema-2 rules, with the server's codes and paths, so the editor's mapping can be seen against fixtures. */
export function fixtureStateIssues(graph: FlowGraph, activeFlows: ReadonlySet<string>): FlowIssue[] {
  const issues: FlowIssue[] = [];
  const state = (graph.state ?? {}) as Readonly<Record<string, Var>>;
  const add = (code: string, step: string | undefined, message: string, path: string) => { issues.push({ code, severity: 'error', ...(step === undefined ? {} : { step }), message, path }); };
  for (const name of Object.keys(state)) if (SYSTEM_KEYS.has(name)) add('state_key_reserved', undefined, `${name} is a system key; pick another name`, `state.${name}`);
  for (const n of graph.nodes) {
    const sets = (n['set'] ?? {}) as Readonly<Record<string, Readonly<Record<string, unknown>>>>;
    for (const [event, writes] of Object.entries(sets)) for (const key of Object.keys(writes)) if (!(key in state)) add('state_key_undeclared', n.id, `${key} is not declared in the state block`, `steps.${n.id}.set.${event}.${key}`);
    const when = (n['when'] ?? {}) as unknown as Readonly<Record<string, readonly Rt[]>>;
    for (const [event, routes] of Object.entries(when)) {
      const seen = new Set<string>();
      routes.forEach((route, i) => {
        const at = `steps.${n.id}.when.${event}.${String(i)}`;
        const v = state[route.key];
        if (!v) add('state_key_undeclared', n.id, `${route.key} is not declared in the state block`, `${at}.key`);
        else if (v.type === 'enum' && route.eq !== undefined && !(Array.isArray(v.values) && v.values.includes(route.eq))) add('state_value_wrong', n.id, `${route.key} must be one of the values`, `${at}.eq`);
        const cond = `${route.key}=${JSON.stringify(route.eq)}`;
        if (seen.has(cond)) add('when_duplicate', n.id, `two routes on ${event} test the same condition`, at);
        seen.add(cond);
      });
    }
    if (n.type === 'call' && typeof n['flow'] === 'string' && n['flow'] !== graph.flow && !activeFlows.has(n['flow'])) add('call_unknown_flow', n.id, `flow ${n['flow']} has no active version to call`, `steps.${n.id}.flow`);
  }
  return issues;
}

/** Mermaid text in the shape of synapse/workers/flow_graph.py mermaid(): enter and wait nodes, events, dotted routes. */
export function fixturePicture(graph: FlowGraph): string {
  const lines = ['graph TD', `  __start__ --> ${graph.start}__enter`];
  for (const n of graph.nodes) lines.push(`  ${n.id}__enter --> ${n.id}__wait`);
  for (const e of graph.edges) lines.push(`  ${e.from}__wait -- ${e.event} --> ${e.to}__enter`);
  for (const n of graph.nodes) {
    const when = (n['when'] ?? {}) as unknown as Readonly<Record<string, readonly Rt[]>>;
    for (const [event, routes] of Object.entries(when)) for (const r of routes) lines.push(`  ${n.id}__wait -. "${event} if ${r.key}${r.eq === undefined ? '' : `=${String(r.eq)}`}" .-> ${r.to}__enter`);
    if (n.type === 'call') lines.push(`  ${n.id}__enter --> __end__`);
  }
  return lines.join('\n');
}
