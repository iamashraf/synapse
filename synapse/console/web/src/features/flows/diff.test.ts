import { describe, expect, it } from 'vitest';
import type { FlowGraph } from '@/api';
import { lostCardV4, lostCardV5 } from '@/api/fixtures/lostCardLine';
import { diffGraphs, diffMarks, impactSummary, isSame, listChange } from './diff';

const graph = (over: Partial<FlowGraph> = {}): FlowGraph => ({
  schema: 1, flow: 'f', description: 'd', start: 'a',
  nodes: [{ id: 'a', type: 'say', text: 'hi' }, { id: 'b', type: 'end' }],
  edges: [{ from: 'a', event: 'done', to: 'b' }],
  ...over,
});

describe('diffGraphs', () => {
  it('finds nothing in equal graphs', () => { expect(isSame(diffGraphs(graph(), graph()))).toBe(true); });
  it('finds added and removed steps and connections, changed fields and a new start', () => {
    const next = graph({
      start: 'c',
      nodes: [{ id: 'a', type: 'say', text: 'hello' }, { id: 'c', type: 'say', text: 'new' }],
      edges: [{ from: 'c', event: 'done', to: 'a' }],
    });
    const d = diffGraphs(graph(), next);
    expect(d.added.map((n) => n.id)).toEqual(['c']);
    expect(d.removed.map((n) => n.id)).toEqual(['b']);
    expect(d.changed).toEqual([{ id: 'a', type: 'say', fields: [{ name: 'text', from: 'hi', to: 'hello' }] }]);
    expect(d.edgesAdded).toHaveLength(1);
    expect(d.edgesRemoved).toHaveLength(1);
    expect(d.start).toEqual({ from: 'a', to: 'c' });
  });
});

describe('diffGraphs state', () => {
  it('sees a state-only edit, counts it and says so in the impact line', () => {
    const d = diffGraphs(graph({ state: { n: 'int' } }), graph({ state: { n: 'str' } }));
    expect(d.state).toBe(true);
    expect(isSame(d)).toBe(false);
    expect(impactSummary(d)).toContain('data declarations changed');
    expect(isSame(diffGraphs(graph({ state: { n: 'int' } }), graph({ state: { n: 'int' } })))).toBe(true);
  });
});

describe('diffMarks', () => {
  it('marks v4 to v5: the new step, the changed step, one new tool and the six new connections', () => {
    const { marks, merged } = diffMarks(lostCardV4, lostCardV5);
    expect(marks.nodes).toEqual({ order_confirm: 'added', lost_card: 'changed' });
    expect(marks.attachments).toEqual({ 'lost_card:tool:order_replacement_card': 'added' });
    const added = Object.keys(marks.edges).filter((id) => marks.edges[id] === 'added');
    expect(added).toHaveLength(6);
    expect(Object.keys(marks.edges)).toHaveLength(6);
    expect(added).toContain('lost_card:confirm_order_replacement_card:order_confirm');
    expect(added.filter((id) => id.startsWith('order_confirm:'))).toHaveLength(5);
    expect(merged.nodes).toHaveLength(7);
  });

  it('marks v5 to v4 the other way and keeps the removed step and tool in the merged graph', () => {
    const { marks, merged } = diffMarks(lostCardV5, lostCardV4);
    expect(marks.nodes).toEqual({ order_confirm: 'removed', lost_card: 'changed' });
    expect(marks.attachments).toEqual({ 'lost_card:tool:order_replacement_card': 'removed' });
    expect(new Set(Object.values(marks.edges))).toEqual(new Set(['removed']));
    expect(merged.nodes.map((n) => n.id)).toContain('order_confirm');
    expect(merged.edges).toHaveLength(23);
    expect(merged.nodes.find((n) => n.id === 'lost_card')?.['tools']).toContain('order_replacement_card');
  });

  it('leaves diffGraphs alone', () => {
    const d = diffGraphs(lostCardV4, lostCardV5);
    expect(d.added.map((n) => n.id)).toEqual(['order_confirm']);
    expect(d.edgesAdded).toHaveLength(6);
  });
});

describe('listChange and impactSummary', () => {
  it('splits two JSON string lists into added, removed and kept', () => {
    expect(listChange('["a","b"]', '["b","c"]')).toEqual({ added: ['c'], removed: ['a'], kept: ['b'] });
  });
  it('gives null unless both are JSON string lists', () => {
    expect(listChange('', '["a"]')).toBeNull();
    expect(listChange('hello', '["a"]')).toBeNull();
    expect(listChange('[1]', '["a"]')).toBeNull();
    expect(listChange('{"a":1}', '["a"]')).toBeNull();
  });
  it('sums up the steps', () => {
    expect(impactSummary(diffGraphs(lostCardV4, lostCardV5))).toBe('1 step added (order_confirm), 1 changed (lost_card).');
    expect(impactSummary(diffGraphs(lostCardV5, lostCardV4))).toBe('1 step changed (lost_card), 1 removed (order_confirm).');
    expect(impactSummary(diffGraphs(lostCardV4, lostCardV4))).toBe('No steps were added, changed or removed.');
    const rewired = { ...lostCardV4, edges: lostCardV4.edges.slice(1) };
    expect(impactSummary(diffGraphs(lostCardV4, rewired))).toBe('No steps changed. 1 connection removed.');
  });
});
