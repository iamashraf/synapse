import { describe, expect, it } from 'vitest';
import type { FlowGraph } from '@/api';
import { fixtureFlowVersion } from '@/api/fixtures/data';
import { parseFlowGraph } from '@/api/schemas';
import {
  MAX_STATE_KEYS, SYSTEM_KEYS, dropKey, fits, graphOnly, keyUses, moveEvent, nameProblem, putKey, retype, routesOf, routesPatch, setPatch, setsOf, stateOf, withSchema,
} from './flowState';
import { initEditor, isDirty, reduce, type EditorState } from './state';

const v1 = fixtureFlowVersion('card-lost', 'v002');
if (!v1) throw new Error('no fixture');

const v2: FlowGraph = parseFlowGraph({
  schema: 2,
  flow: 'card_state',
  description: '',
  start: 'ask',
  state: {
    card_kind: { type: 'enum', values: ['debit', 'credit'], default: 'debit', reducer: 'last' },
    asked_twice: { type: 'bool', default: false, reducer: 'latch' },
  },
  nodes: [
    { id: 'ask', type: 'confirm', set: { no: { asked_twice: true } } },
    { id: 'agent', type: 'agent', when: { timeout: [{ key: 'asked_twice', to: 'bye' }, { key: 'card_kind', eq: 'credit', to: 'hand' }] } },
    { id: 'hand', type: 'call', flow: 'dispute_line', carry: ['card_kind'] },
    { id: 'bye', type: 'end' },
  ],
  edges: [
    { from: 'ask', event: 'yes', to: 'agent' },
    { from: 'ask', event: 'no', to: 'agent' },
    { from: 'agent', event: 'timeout', to: 'bye' },
    { from: 'hand', event: 'error', to: 'bye' },
  ],
});

const run = (state: EditorState, graph: FlowGraph) => reduce(state, { type: 'editGraph', graph, notice: null });

describe('flow state rules', () => {
  it('lists the 13 system keys of synapse/flow/model.py', () => {
    expect(SYSTEM_KEYS).toHaveLength(13);
    expect(SYSTEM_KEYS).toContain('tier');
    expect(MAX_STATE_KEYS).toBe(16);
  });

  it('checks a name: system key, pattern, length, double underscore, taken', () => {
    const taken = new Set(['card_kind']);
    expect(nameProblem('tier', taken)).toBe('tier is a system key: the call record owns it. Pick another name, for example card_tier.');
    expect(nameProblem('Card', taken)).toBe('Use lowercase letters, digits and single underscores, starting with a letter.');
    expect(nameProblem('a__b', taken)).toBe('Use lowercase letters, digits and single underscores, starting with a letter.');
    expect(nameProblem('a'.repeat(35), taken)).toBe('Names can be up to 32 characters. This one has 35.');
    expect(nameProblem('card_kind', taken)).toBe('card_kind is already a key in this flow.');
    expect(nameProblem('', taken)).toBe('Give the key a name.');
    expect(nameProblem('card_tier', taken)).toBeNull();
  });

  it('a value fits its type strictly: true is not a number, an id is lowercase', () => {
    expect(fits({ type: 'int', default: 0, reducer: 'last' }, true)).toBe(false);
    expect(fits({ type: 'int', default: 0, reducer: 'last' }, 3)).toBe(true);
    expect(fits({ type: 'str', default: 'a', reducer: 'last' }, 'Free text')).toBe(false);
    expect(fits({ type: 'enum', values: ['a', 'b'], default: 'a', reducer: 'last' }, 'c')).toBe(false);
  });

  it('a type change resets the default, drops values and a reducer that no longer fits', () => {
    expect(retype({ type: 'bool', default: true, reducer: 'latch' }, 'int')).toEqual({ type: 'int', default: 0, reducer: 'last' });
    expect(retype({ type: 'enum', values: ['a', 'b'], default: 'a', reducer: 'last' }, 'str')).toEqual({ type: 'str', default: '', reducer: 'last' });
    expect(retype({ type: 'int', default: 2, reducer: 'add' }, 'enum')).toEqual({ type: 'enum', values: [], default: '', reducer: 'last' });
  });

  it('finds every use of a key: set, route and carry', () => {
    expect(keyUses(v2, 'card_kind').map((u) => u.path)).toEqual(['steps.agent.when.timeout.1.key', 'steps.hand.carry.0']);
    expect(keyUses(v2, 'asked_twice').map((u) => u.path)).toEqual(['steps.ask.set.no.asked_twice', 'steps.agent.when.timeout.0.key']);
  });

  it('a rename carries every use along', () => {
    const renamed = putKey(v2, 'card_kind', 'kind_of_card', stateOf(v2)['card_kind'] ?? { type: 'bool', default: false, reducer: 'last' });
    expect(Object.keys(stateOf(renamed))).toEqual(['kind_of_card', 'asked_twice']);
    expect(keyUses(renamed, 'kind_of_card')).toHaveLength(2);
    expect(keyUses(renamed, 'card_kind')).toHaveLength(0);
  });

  it('removing the last key drops the state block entirely', () => {
    const one = putKey(v1.graph, null, 'tries', { type: 'int', default: 0, reducer: 'add' });
    expect(one.state).toEqual({ tries: { type: 'int', default: 0, reducer: 'add' } });
    expect('state' in dropKey(one, 'tries')).toBe(false);
  });

  it('set and route patches never leave an empty container', () => {
    const ask = v2.nodes[0];
    if (!ask) throw new Error('no step');
    expect(setPatch(ask, 'no', {})).toEqual({ set: null });
    expect(setPatch(ask, 'yes', { asked_twice: false })).toEqual({ set: { no: { asked_twice: true }, yes: { asked_twice: false } } });
    expect(routesPatch(ask, 'no', [])).toEqual({ when: null });
  });

  it('an event rename moves its set and routes; a delete drops them', () => {
    const renamed = moveEvent(v2, 'agent', 'timeout', 'max_turns');
    expect(renamed.nodes[1]?.['when']).toEqual({ max_turns: [{ key: 'asked_twice', to: 'bye' }, { key: 'card_kind', eq: 'credit', to: 'hand' }] });
    expect('when' in (moveEvent(v2, 'agent', 'timeout', null).nodes[1] ?? {})).toBe(false);
  });

  it('a flow is graph only while it uses state, set, when or a call step', () => {
    expect(graphOnly(v1.graph)).toBe(false);
    expect(graphOnly(v2)).toBe(true);
  });

  it('schema goes to 2 with the first field and back to 1 with the last, never on an unrelated edit', () => {
    const plain = v1.graph;
    const typed = withSchema(plain, putKey(plain, null, 'tries', { type: 'int', default: 0, reducer: 'last' }));
    expect(typed.schema).toBe(2);
    expect(withSchema(typed, dropKey(typed, 'tries')).schema).toBe(1);
    // A loaded schema-2 document without any typed field stays as it was.
    const bare = { ...plain, schema: 2 };
    expect(withSchema(bare, { ...bare, description: 'x' }).schema).toBe(2);
  });
});

describe('editor reducer with flow state', () => {
  it('declaring and removing a key gives back the exact plain document', () => {
    const base = initEditor(v1.graph, v1.layout, v1.sha256);
    const added = run(base, putKey(base.graph, null, 'tries', { type: 'int', default: 0, reducer: 'add' }));
    expect(added.graph.schema).toBe(2);
    expect(isDirty(added)).toBe(true);
    const removed = run(added, dropKey(added.graph, 'tries'));
    expect(JSON.stringify(removed.graph)).toBe(JSON.stringify(v1.graph));
    expect(isDirty(removed)).toBe(false);
  });

  it('a parsed plain flow (state left undefined by the parser) is clean again after a key comes and goes', () => {
    const parsed = parseFlowGraph(JSON.parse(JSON.stringify(v1.graph)));
    const base = initEditor(parsed, null, 'k');
    const back = run(run(base, putKey(parsed, null, 'k1', { type: 'bool', default: false, reducer: 'last' })), parsed);
    expect(isDirty(run(base, dropKey(putKey(parsed, null, 'k1', { type: 'bool', default: false, reducer: 'last' }), 'k1')))).toBe(false);
    expect(JSON.stringify(back.graph)).toBe(JSON.stringify(parsed));
  });

  it('a set added and removed on a step also gives back the exact plain document', () => {
    const base = initEditor(v1.graph, v1.layout, v1.sha256);
    const keyed = run(base, putKey(base.graph, null, 'done', { type: 'bool', default: false, reducer: 'last' }));
    const node = keyed.graph.nodes[0];
    if (!node) throw new Error('no step');
    const set = reduce(keyed, { type: 'updateNode', id: node.id, patch: setPatch(node, 'done', { done: true }) });
    const unset = reduce(set, { type: 'updateNode', id: node.id, patch: setPatch(set.graph.nodes[0] ?? node, 'done', {}) });
    const plain = run(unset, dropKey(unset.graph, 'done'));
    expect(JSON.stringify(plain.graph)).toBe(JSON.stringify(v1.graph));
  });

  it('deleting an edge drops the set and routes of its event; renaming its event moves them', () => {
    const base = initEditor(v2, null, 'k');
    const renamed = reduce(base, { type: 'updateEdge', id: 'agent:timeout:bye', patch: { event: 'max_turns' } });
    expect(Object.keys(renamed.graph.nodes[1]?.['when'] ?? {})).toEqual(['max_turns']);
    const gone = reduce(base, { type: 'deleteEdge', id: 'ask:no:agent', from: 'ask' });
    expect('set' in (gone.graph.nodes[0] ?? {})).toBe(false);
  });

  it('deleting a step drops the routes that went to it', () => {
    const base = reduce(initEditor(v2, null, 'k'), { type: 'select', selection: { kind: 'node', id: 'hand' } });
    const s = reduce(base, { type: 'deleteSelection' });
    expect(s.graph.nodes[1]?.['when']).toEqual({ timeout: [{ key: 'asked_twice', to: 'bye' }] });
  });

  it('a document with state survives a parse and serialise round trip unchanged', () => {
    const wire = JSON.parse(JSON.stringify(v2)) as unknown;
    expect(JSON.stringify(parseFlowGraph(wire))).toBe(JSON.stringify(v2));
  });
});

describe('a malformed draft still reads', () => {
  const node = { id: 's', type: 'say', set: { ok: 'x', bad: { k: 1 } }, when: { ok: { key: 'x' }, bad: [{ key: 'k', to: 'end' }, 5], good: [{ key: 'k', eq: true, to: 'end' }] } };
  it('keeps only the well-formed events, so the editor opens and the server issue can be fixed', () => {
    expect(setsOf(node)).toEqual({ bad: { k: 1 } });
    expect(Object.keys(routesOf(node))).toEqual(['good']);
    expect(keyUses({ nodes: [node], edges: [] } as unknown as FlowGraph, 'k')).toHaveLength(2);
  });
});
