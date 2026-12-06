import { describe, expect, it } from 'vitest';
import { parseDraftAck, parseFlowGraph, parseFlowVersion, parseValidation } from './schemas';

/** The server's graph view of a schema-2 flow (synapse/flow/graphview.py): `state` at the top, `set` and `when` on nodes, a call step. */
const v2 = {
  schema: 2,
  flow: 'card_kind_line',
  description: '',
  start: 'front',
  state: {
    card_kind: { type: 'enum', values: ['debit', 'credit'], default: 'debit', reducer: 'last' },
    asked_twice: { type: 'bool', default: false, reducer: 'latch' },
  },
  nodes: [
    { id: 'front', type: 'agent', agent: 'front_door', tools: [], max_turns: 200, timeout_s: 1800, set: { timeout: { asked_twice: true } } },
    { id: 'ask', type: 'confirm', action: 'request_freeze', timeout_s: 120, when: { no: [{ key: 'card_kind', eq: 'credit', to: 'bye' }, { key: 'asked_twice', to: 'bye' }] } },
    { id: 'handover', type: 'call', flow: 'dispute_line', carry: ['card_kind'] },
    { id: 'bye', type: 'end', line: null },
  ],
  edges: [{ from: 'front', event: 'timeout', to: 'ask' }, { from: 'handover', event: 'error', to: 'bye' }],
};

describe('schema 2 flow documents', () => {
  it('a raw graph with state, set, when and a call step round-trips without loss', () => {
    const parsed = parseFlowGraph(JSON.parse(JSON.stringify(v2)));
    expect(JSON.parse(JSON.stringify(parsed))).toEqual(v2);
  });

  it('a v1 graph still parses with no state key', () => {
    const { state: _, ...v1 } = { ...v2, schema: 1 };
    const parsed = parseFlowGraph(v1);
    expect('state' in parsed && parsed.state !== undefined).toBe(false);
  });

  it('a version read keeps the state block', () => {
    const got = parseFlowVersion({ name: 'card_kind_line', version: 'v001', state: 'candidate', sha256: 'a'.repeat(64), graph: v2, layout: null, can: [] });
    expect(got.graph.state).toEqual(v2.state);
  });

  it('validate and draft answers carry the picture and each issue its path; older answers without them still parse', () => {
    const answer = parseValidation({
      ok: false,
      issues: [{ code: 'state_key_undeclared', severity: 'error', step: 'front', message: 'nope is not declared in the state block', path: 'steps.front.set.timeout.nope' }],
      coverage: { edges: 2, covered: 2 },
      picture: 'graph TD\n  begin --> front__enter',
    });
    expect(answer.picture).toBe('graph TD\n  begin --> front__enter');
    expect(answer.issues[0]?.path).toBe('steps.front.set.timeout.nope');
    expect(parseValidation({ ok: true, issues: [], coverage: { edges: 0, covered: 0 } }).picture).toBeUndefined();
    expect(parseDraftAck({ version: 'v001', state: 'candidate', sha256: 'a'.repeat(64), picture: 'graph TD' }).picture).toBe('graph TD');
    expect(parseDraftAck({ version: 'v001', state: 'candidate', sha256: 'a'.repeat(64) }).picture).toBeUndefined();
  });
});
