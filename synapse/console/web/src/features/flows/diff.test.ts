import { describe, expect, it } from 'vitest';
import type { FlowGraph } from '@/api';
import { diffGraphs, isSame } from './diff';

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
