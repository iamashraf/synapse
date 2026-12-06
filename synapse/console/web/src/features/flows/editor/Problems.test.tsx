import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { FlowGraph } from '@/api';
import { Problems, graphOnly } from './Problems';

const graph: FlowGraph = { schema: 2, flow: 'f', description: '', start: 'a', nodes: [{ id: 'a', type: 'end' }], edges: [] };

describe('Problems with schema-2 checks', () => {
  it('shows the field path of an issue and the compiled graph picture', async () => {
    render(<Problems graph={graph} onJump={vi.fn()} picture={'graph TD\n  begin --> a__enter'}
      issues={[{ code: 'state_key_undeclared', severity: 'error', step: 'a', message: 'nope is not declared', path: 'steps.a.set.ok.nope' }]} />);
    expect(screen.getByText('steps.a.set.ok.nope')).toBeTruthy();
    await userEvent.click(screen.getByText('Graph picture (Mermaid)'));
    expect(screen.getByText(/begin --> a__enter/)).toBeTruthy();
  });

  it('shows no picture section when there is no picture', () => {
    render(<Problems graph={graph} onJump={vi.fn()} issues={[]} />);
    expect(screen.queryByText('Graph picture (Mermaid)')).toBeNull();
  });

  it('graphOnly: a graph that uses state, set, when or a call step', () => {
    expect(graphOnly(graph)).toBe(false);
    expect(graphOnly({ ...graph, state: { k: { type: 'bool', default: false } } })).toBe(true);
    expect(graphOnly({ ...graph, nodes: [{ id: 'a', type: 'call', flow: 'g' }] })).toBe(true);
    expect(graphOnly({ ...graph, nodes: [{ id: 'a', type: 'end', when: { ok: [] } }] })).toBe(true);
    expect(graphOnly({ ...graph, nodes: [{ id: 'a', type: 'end', set: { ok: {} } }] })).toBe(true);
  });
});
