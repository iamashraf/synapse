import { act, renderHook } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { FlowGraph } from '@/api';
import { useFlowEditor } from './useFlowEditor';

const graph = (id: string): FlowGraph => ({ schema: 1, flow: 'f', description: '', start: id, nodes: [{ id, type: 'end' }], edges: [] });

it('reset loads a new baseline: clean, no undo, new graph', () => {
  const { result } = renderHook(() => useFlowEditor({ graph: graph('a'), layout: null, key: 'k1' }, undefined));
  act(() => { result.current.move('a', { x: 5, y: 5 }); result.current.moveEnd(); });
  expect(result.current.canUndo).toBe(true);
  act(() => { result.current.reset(graph('b'), null, 'k2'); });
  expect(result.current.state.graph.start).toBe('b');
  expect(result.current.dirty).toBe(false);
  expect(result.current.canUndo).toBe(false);
});
