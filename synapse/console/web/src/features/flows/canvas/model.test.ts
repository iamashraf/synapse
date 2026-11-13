import { describe, expect, it } from 'vitest';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
import type { FlowGraph } from '@/api';
import { autoLayout, kindOf, pathMarks, toViewModel } from './model';

const version = (name: string, v: string) => {
  const found = fixtureFlowVersion(name, v);
  if (!found) throw new Error('no fixture');
  return found;
};
const n = (id: string, type = 'say') => ({ id, type });
const graph = (start: string, nodes: string[], edges: [string, string, string][]): FlowGraph => ({
  schema: 'synapse.flow/1', flow: 'x', description: '', start, nodes: nodes.map((id) => n(id)), edges: edges.map(([from, event, to]) => ({ from, event, to })),
});

describe('toViewModel', () => {
  it('converts card-lost with its saved layout and catalogue-derived labels', () => {
    const v = version('card-lost', 'v002');
    const model = toViewModel(v.graph, v.layout, fixtureCatalogue);
    expect(model.nodes).toHaveLength(8);
    expect(model.edges).toHaveLength(10);
    const greet = model.nodes.find((x) => x.id === 'greet');
    expect(greet).toMatchObject({ label: 'Hello, you have reached the…', subtitle: 'say', x: 0, y: 0 });
    expect(model.nodes.find((x) => x.id === 'handoff')).toMatchObject({ x: 260, y: 360 });
    expect(model.edges[2]).toEqual({ id: 'ask_card:failed:handoff', from: 'ask_card', to: 'handoff', event: 'failed', line: 'sorry-again' });
  });

  it('uses the id when there is no catalogue or the type has no text field', () => {
    const v = version('card-lost', 'v002');
    expect(toViewModel(v.graph, v.layout).nodes.every((x) => x.label === x.id)).toBe(true);
    expect(toViewModel(v.graph, v.layout, fixtureCatalogue).nodes.find((x) => x.id === 'finish')?.label).toBe('finish');
  });

  it('suffixes parallel edges so ids stay unique', () => {
    const model = toViewModel(graph('a', ['a', 'b'], [['a', 'go', 'b'], ['a', 'go', 'b'], ['a', 'go', 'b']]), null);
    expect(model.edges.map((e) => e.id)).toEqual(['a:go:b', 'a:go:b:1', 'a:go:b:2']);
  });

  it('drops edges whose ends are not steps', () => {
    expect(toViewModel(graph('a', ['a'], [['a', 'go', 'ghost']]), null).edges).toEqual([]);
  });

  it('keeps saved positions and lays out only the missing steps', () => {
    const g = graph('a', ['a', 'b'], [['a', 'go', 'b']]);
    const model = toViewModel(g, { a: { x: 999, y: 7 } });
    expect(model.nodes[0]).toMatchObject({ x: 999, y: 7 });
    expect(model.nodes[1]).toMatchObject({ x: 250, y: 0 });
  });
});

describe('autoLayout', () => {
  it('puts depth in columns by BFS from start, rows by first appearance', () => {
    const g = graph('a', ['a', 'b', 'c', 'd'], [['a', 'x', 'c'], ['a', 'y', 'b'], ['c', 'z', 'd'], ['b', 'z', 'd']]);
    expect(autoLayout(g)).toEqual({ a: { x: 0, y: 0 }, c: { x: 250, y: 0 }, b: { x: 250, y: 100 }, d: { x: 500, y: 0 } });
  });

  it('is deterministic', () => {
    const v = version('branch-hours', 'v001');
    expect(autoLayout(v.graph)).toEqual(autoLayout(v.graph));
  });

  it('puts steps start cannot reach in a final column, in node order', () => {
    const g = graph('a', ['a', 'b', 'u1', 'u2'], [['a', 'x', 'b']]);
    const at = autoLayout(g);
    expect(at['u1']).toEqual({ x: 500, y: 0 });
    expect(at['u2']).toEqual({ x: 500, y: 100 });
  });

  it('survives a cycle and a missing start', () => {
    expect(Object.keys(autoLayout(graph('a', ['a', 'b'], [['a', 'x', 'b'], ['b', 'x', 'a']])))).toHaveLength(2);
    expect(autoLayout(graph('nope', ['a'], []))['a']).toEqual({ x: 0, y: 0 });
  });

  it('lays out the 40-step chain across 40 columns', () => {
    const at = autoLayout(version('branch-hours', 'v001').graph);
    expect(Object.keys(at)).toHaveLength(40);
    expect(at['step_01']).toEqual({ x: 0, y: 0 });
  });
});

describe('kindOf and pathMarks', () => {
  it('maps known types to a group and falls back to neutral', () => {
    expect(kindOf('agent').group).toBe('agent');
    expect(kindOf('escalate').group).toBe('human');
    expect(kindOf('brand-new-type')).toEqual({ group: 'neutral', icon: 'flow' });
  });

  it('marks an edge taken only when the next entry is its target', () => {
    const model = toViewModel(version('card-lost', 'v002').graph, null);
    const marks = pathMarks(model.edges, [
      { step: 'greet', event: 'done', at: 't1' },
      { step: 'ask_card', event: 'failed', at: 't2' },
      { step: 'handoff', event: 'x', at: 't3' },
    ]);
    expect([...marks.edges]).toEqual(['greet:done:ask_card', 'ask_card:failed:handoff']);
    expect([...marks.nodes]).toEqual(['greet', 'ask_card', 'handoff']);
    expect(pathMarks(model.edges, [{ step: 'greet', event: 'done', at: 't' }]).edges.size).toBe(0);
  });
});
