import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { Catalogue, FlowGraph } from '@/api';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
import { parseFlowGraph } from '@/api/schemas';
import { Inspector, type InspectorEdit } from './Inspector';
import { StepList } from './StepList';
import { useFlowEditor } from './useFlowEditor';

const found = fixtureFlowVersion('card-lost', 'v002');
if (!found) throw new Error('no fixture');
const cardLost = found.graph;

/** A slice of the real gateway catalogue: its kinds (string, int, bool, enum, list, map) and a line whose text is markup. */
const real: Catalogue = {
  ...fixtureCatalogue,
  stepTypes: [
    ...fixtureCatalogue.stepTypes.filter((t) => t.type !== 'say'),
    {
      type: 'say',
      fields: [
        { name: 'lines', kind: 'map', required: false, max: 64 },
        { name: 'line', kind: 'string', required: true, max: 32 },
        { name: 'required', kind: 'bool', required: false },
        { name: 'timeout_s', kind: 'int', required: true, min: 5, max: 120 },
        { name: 'tools', kind: 'list', required: false },
        { name: 'mood', kind: 'enum', required: false, options: ['calm', 'brisk'] },
        { name: 'odd', kind: 'mystery', required: false },
      ],
      events: { fixed: ['ok', 'timeout'], prefixes: ['choice_'] },
    },
  ],
  lines: [...fixtureCatalogue.lines, { id: 'HELLO', kind: 'fixed', label: 'Hello', text: '<b>Welcome</b> to the bank' }],
};

const sayGraph = (extra: Record<string, unknown> = {}): FlowGraph => ({
  schema: 1, flow: 'f', description: '', start: 'greet',
  nodes: [{ id: 'greet', type: 'say', line: 'HELLO', timeout_s: 20, lines: { a: 'x' }, odd: { deep: [1] }, ...extra }, { id: 'bye', type: 'end', outcome: 'resolved' }],
  edges: [{ from: 'greet', event: 'ok', to: 'bye' }, { from: 'greet', event: 'choice_a', to: 'bye', line: 'HELLO' }],
});

interface HarnessProps { readonly graph?: FlowGraph; readonly catalogue?: Catalogue; readonly reason?: string; readonly start?: { kind: 'node' | 'edge'; id: string } }

/** The inspector and the list on one real editor state; the graph is printed so a test can parse it. */
function Harness({ graph = cardLost, catalogue = fixtureCatalogue, reason, start }: HarnessProps) {
  const ed = useFlowEditor({ graph, layout: null, key: 'k' }, catalogue);
  const edit: InspectorEdit | undefined = reason === undefined ? { updateNode: ed.updateNode, updateEdge: ed.updateEdge, setStart: ed.setStart, remove: ed.remove } : undefined;
  const selection = ed.state.selection.kind === null && start ? start : ed.state.selection;
  return (
    <>
      <button type="button" onClick={() => { if (start) ed.select(start); }}>pick</button>
      <StepList graph={ed.state.graph} catalogue={catalogue} selection={selection} onSelect={ed.select} onDelete={reason === undefined ? ed.remove : undefined} onConnect={reason === undefined ? ed.connect : undefined} />
      <Inspector graph={ed.state.graph} catalogue={catalogue} selection={selection} select={ed.select} edit={edit} reason={reason} />
      <pre data-testid="graph">{JSON.stringify(ed.state.graph)}</pre>
    </>
  );
}
const graphOut = () => parseFlowGraph(JSON.parse(screen.getByTestId('graph').textContent));
const panel = (name = 'Step settings') => screen.getByRole('complementary', { name });
const node = (id: string) => graphOut().nodes.find((n) => n.id === id);

describe('Inspector fields', () => {
  it('renders a control per catalogue kind and a read-only JSON for the rest', () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const p = within(panel());
    expect(p.getByRole<HTMLSelectElement>('combobox', { name: 'line' }).value).toBe('HELLO');
    const timeout = p.getByRole<HTMLInputElement>('textbox', { name: 'timeout_s' });
    expect(timeout.inputMode).toBe('numeric');
    expect(p.getByText('Between 5 and 120.')).toBeTruthy();
    expect(p.getByRole('checkbox', { name: 'required' })).toBeTruthy();
    expect(within(p.getByRole('combobox', { name: 'mood' })).getAllByRole('option').map((o) => o.textContent)).toEqual(['(none)', 'calm', 'brisk']);
    const lines = p.getByRole<HTMLInputElement>('textbox', { name: 'lines' });
    expect(lines.readOnly).toBe(true);
    expect(lines.value).toBe('{"a":"x"}');
    expect(p.getByRole<HTMLInputElement>('textbox', { name: 'odd' }).value).toBe('{"deep":[1]}');
    expect(p.getAllByText(/does not edit fields of kind/)).toHaveLength(3);
  });

  it('shows a fixed line text as text, never as markup', () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const p = panel();
    expect(within(p).getAllByText(/<b>Welcome<\/b> to the bank/).length).toBeGreaterThan(0);
    expect(p.querySelector('b')).toBeNull();
  });

  it('shows the tool note for a state-changing tool and the agent and tool pickers from the catalogue', () => {
    render(<Harness start={{ kind: 'node', id: 'block' }} />);
    expect(within(panel()).getByText('This tool changes state. The guard check applies.')).toBeTruthy();
    expect(within(panel()).getByRole('combobox', { name: 'tool' })).toBeTruthy();
  });

  it('checks required, minimum and maximum on blur and writes only a valid value', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const input = within(panel()).getByRole<HTMLInputElement>('textbox', { name: 'timeout_s' });
    await userEvent.clear(input);
    await userEvent.tab();
    expect(within(panel()).getByText('Required.')).toBeTruthy();
    expect(input.getAttribute('aria-invalid')).toBe('true');
    await userEvent.type(input, '2');
    expect(within(panel()).queryByText('Required.')).toBeNull();
    await userEvent.tab();
    expect(within(panel()).getByText('At least 5.')).toBeTruthy();
    await userEvent.clear(input);
    await userEvent.type(input, '500');
    await userEvent.tab();
    expect(within(panel()).getByText('At most 120.')).toBeTruthy();
    expect(node('greet')).toMatchObject({ timeout_s: 20 });
    await userEvent.clear(input);
    await userEvent.type(input, '45');
    await userEvent.tab();
    expect(node('greet')).toMatchObject({ timeout_s: 45 });
  });

  it('edits the graph and the result still parses; an emptied optional field is removed', async () => {
    render(<Harness graph={sayGraph({ tone: 'x' })} catalogue={{ ...real, stepTypes: real.stepTypes.map((t) => (t.type === 'say' ? { ...t, fields: [...t.fields, { name: 'tone', kind: 'string', required: false, max: 5 }] } : t)) }} start={{ kind: 'node', id: 'greet' }} />);
    const tone = within(panel()).getByRole('textbox', { name: 'tone' });
    await userEvent.clear(tone);
    await userEvent.tab();
    expect(node('greet')).not.toHaveProperty('tone');
    await userEvent.type(tone, 'toolong');
    await userEvent.tab();
    expect(within(panel()).getByText('At most 5 characters.')).toBeTruthy();
    await userEvent.click(within(panel()).getByRole('checkbox', { name: 'required' }));
    expect(node('greet')).toMatchObject({ required: true });
    await userEvent.selectOptions(within(panel()).getByRole('combobox', { name: 'mood' }), 'brisk');
    expect(node('greet')).toMatchObject({ mood: 'brisk' });
  });
});

describe('Inspector connections', () => {
  it('limits the event to the catalogue events of the step type, and refuses one that is taken', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'edge', id: 'greet:ok:bye' }} />);
    const select = within(panel('Edge settings')).getByRole<HTMLSelectElement>('combobox', { name: 'Event' });
    const options = within(select).getAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual(['ok', 'timeout', 'Other event']);
    await userEvent.selectOptions(select, 'timeout');
    expect(graphOut().edges[0]).toMatchObject({ event: 'timeout' });
  });

  it('takes a prefixed event as an input that must keep the prefix', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'edge', id: 'greet:choice_a:bye' }} />);
    const p = within(panel('Edge settings'));
    const input = p.getByRole('textbox', { name: 'Other event' });
    expect(p.getByText('Starts with choice_')).toBeTruthy();
    await userEvent.clear(input);
    await userEvent.type(input, 'nope');
    await userEvent.tab();
    expect(p.getByText('Must start with choice_ and continue.')).toBeTruthy();
    await userEvent.clear(input);
    await userEvent.type(input, 'choice_b');
    await userEvent.tab();
    expect(graphOut().edges[1]).toMatchObject({ event: 'choice_b' });
  });

  it('shows the fixed text of the edge line, changes it, and clears it', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'edge', id: 'greet:choice_a:bye' }} />);
    const p = within(panel('Edge settings'));
    expect(p.getAllByText(/<b>Welcome<\/b> to the bank/).length).toBeGreaterThan(0);
    await userEvent.selectOptions(p.getByRole('combobox', { name: 'Line' }), 'No line');
    expect(graphOut().edges[1]?.line).toBeUndefined();
  });

  it('lists outgoing edges with controls and incoming edges as text, deletes an edge, and makes another step the start', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const p = within(panel());
    expect(p.getAllByRole('group').length).toBe(2);
    await userEvent.click(p.getByRole('button', { name: 'Delete edge ok to bye' }));
    expect(graphOut().edges).toHaveLength(1);
    await userEvent.click(within(screen.getByRole('tree')).getByText('bye, end'));
    expect(within(panel()).getByText('choice_a from greet')).toBeTruthy();
    await userEvent.click(within(panel()).getByRole('button', { name: 'Make start step' }));
    expect(graphOut().start).toBe('bye');
  });

  it('disables deleting the start step and says why', () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const button = within(panel()).getByRole('button', { name: 'Delete step' });
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(within(panel()).getByText('The start step cannot be deleted. Make another step the start first.')).toBeTruthy();
    fireEvent.click(button);
    expect(graphOut().nodes).toHaveLength(2);
  });

  it('shows disabled controls and a reason when read only, and no click changes the graph', () => {
    render(<Harness graph={sayGraph()} catalogue={real} reason="No permission" start={{ kind: 'node', id: 'greet' }} />);
    const p = within(panel());
    expect(p.getAllByText('Settings are read only. No permission').length).toBeGreaterThan(0);
    expect(p.getByRole<HTMLInputElement>('textbox', { name: 'timeout_s' }).disabled).toBe(true);
    expect(p.getByRole<HTMLSelectElement>('combobox', { name: 'line' }).disabled).toBe(true);
    expect(p.getByRole<HTMLInputElement>('checkbox', { name: 'required' }).disabled).toBe(true);
    for (const name of ['Make start step', 'Delete step', 'Delete edge ok to bye']) {
      expect(p.getByRole('button', { name }).getAttribute('aria-disabled')).toBe('true');
      fireEvent.click(p.getByRole('button', { name }));
    }
    expect(graphOut()).toEqual(sayGraph());
    expect(screen.queryByRole('button', { name: 'Connect' })).toBeNull();
  });
});

describe('StepList', () => {
  const rows = () => within(screen.getByRole('tree')).getAllByRole('treeitem');

  it('lists the start step first with its outgoing edges beneath', () => {
    render(<Harness graph={sayGraph()} catalogue={real} />);
    expect(rows().map((r) => r.textContent)).toEqual(expect.arrayContaining([expect.stringContaining('greet, say')]));
    expect(rows()[0]?.textContent).toContain('greet, say');
    expect(rows()[0]?.textContent).toContain('start');
    expect(rows()[1]?.textContent).toBe('ok to bye');
    expect(rows()[1]?.getAttribute('aria-level')).toBe('2');
  });

  it('moves with arrows, selects with Enter, shares the selection with the inspector, and has one tab stop', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} />);
    expect(rows().filter((r) => r.tabIndex === 0)).toHaveLength(1);
    act0(rows()[0]);
    await userEvent.keyboard('{ArrowDown}');
    expect(screen.getByRole('complementary', { name: 'Edge settings' })).toBeTruthy();
    expect(rows()[1]?.getAttribute('aria-selected')).toBe('true');
    await userEvent.keyboard('{ArrowUp}');
    expect(screen.getByRole('complementary', { name: 'Step settings' })).toBeTruthy();
    await userEvent.keyboard('{End}{Enter}');
    expect(rows().at(-1)?.getAttribute('aria-selected')).toBe('true');
  });

  it('removes the selected row with Delete and keeps focus in the list', () => {
    render(<Harness graph={sayGraph()} catalogue={real} />);
    act0(rows()[1]);
    fireEvent.keyDown(rows()[1] ?? document.body, { key: 'Delete' });
    expect(graphOut().edges).toHaveLength(1);
    expect(screen.getByRole('tree').contains(document.activeElement)).toBe(true);
  });

  it('connects a step to another with a chosen event', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} />);
    await userEvent.click(within(screen.getByRole('tree')).getByText('greet, say'));
    await userEvent.click(screen.getByRole('button', { name: 'Connect' }));
    const form = screen.getByRole('form', { name: 'Connect this step' });
    expect(within(within(form).getByRole('combobox', { name: 'Event' })).getAllByRole('option').map((o) => o.textContent)).toEqual(['timeout']);
    await userEvent.selectOptions(within(form).getByRole('combobox', { name: 'Target step' }), 'bye');
    await userEvent.click(within(form).getByRole('button', { name: 'Add connection' }));
    expect(graphOut().edges.at(-1)).toEqual({ from: 'greet', event: 'timeout', to: 'bye' });
  });
});

function act0(row: HTMLElement | undefined) {
  if (!row) throw new Error('no row');
  row.focus();
}
