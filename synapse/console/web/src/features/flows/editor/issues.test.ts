import { describe, expect, it } from 'vitest';
import type { FlowGraph, FlowIssue } from '@/api';
import { blockingCount, placeIssues } from './issues';

const graph: FlowGraph = {
  schema: 1, flow: 'f', description: '',
  start: 'a',
  nodes: [{ id: 'a', type: 'say' }, { id: 'b', type: 'end' }],
  edges: [{ from: 'a', event: 'done', to: 'b' }],
};
const issue = (over: Partial<FlowIssue>): FlowIssue => ({ code: 'c', severity: 'error', message: 'm', ...over });

describe('placeIssues', () => {
  it('puts a step issue on the node, a step and event issue on the edge, and the rest in unplaced', () => {
    const placed = placeIssues(graph, [issue({ step: 'a', message: 'on node' }), issue({ step: 'a', event: 'done', message: 'on edge' }), issue({ message: 'flow level' }), issue({ step: 'gone', message: 'unknown step' })], true);
    expect(placed.byId['a']?.map((i) => i.message)).toEqual(['on node']);
    expect(placed.byId['a:done:b']?.map((i) => i.message)).toEqual(['on edge']);
    expect(placed.unplaced.map((i) => i.message)).toEqual(['flow level', 'unknown step']);
  });

  it('puts a step issue whose event matches no edge on the node', () => {
    expect(placeIssues(graph, [issue({ step: 'a', event: 'nope' })], true).byId['a']).toHaveLength(1);
  });

  it('lists every step and edge with no issue as valid only when the result is current', () => {
    expect(placeIssues(graph, [], true).byId).toEqual({ a: [], b: [], 'a:done:b': [] });
    expect(placeIssues(graph, [issue({ step: 'b' })], false).byId).toEqual({ b: [expect.objectContaining({ code: 'c' })] });
  });
});

describe('blockingCount', () => {
  it('counts errors, not warnings', () => {
    expect(blockingCount([issue({}), issue({ severity: 'warning' }), issue({})])).toBe(2);
  });
});
