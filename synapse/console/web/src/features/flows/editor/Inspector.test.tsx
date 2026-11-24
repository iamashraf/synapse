import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { Catalogue, FlowGraph } from '@/api';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
import { lostCardV5 } from '@/api/fixtures/lostCardLine';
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
    expect(p.getAllByRole<HTMLSelectElement>('combobox', { name: 'Line' })[0]?.value).toBe('HELLO');
    const timeout = p.getByRole<HTMLInputElement>('textbox', { name: 'Time limit (seconds)' });
    expect(timeout.inputMode).toBe('numeric');
    expect(p.getByText('Between 5 and 120.')).toBeTruthy();
    expect(p.getByRole('checkbox', { name: 'Required' })).toBeTruthy();
    expect(within(p.getByRole('combobox', { name: 'mood' })).getAllByRole('option').map((o) => o.textContent)).toEqual(['(none)', 'calm', 'brisk']);
    expect(p.queryByRole('textbox', { name: 'lines' })).toBeNull();
    expect(p.queryByText('{"a":"x"}')).toBeNull();
    expect(p.getByRole<HTMLInputElement>('textbox', { name: 'odd' }).value).toBe('{"deep":[1]}');
    expect(p.getAllByText(/does not edit fields of kind/)).toHaveLength(1);
    expect(p.getByRole('group', { name: 'Tools' })).toBeTruthy();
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
    expect(within(panel()).getByRole('combobox', { name: 'Tool' })).toBeTruthy();
  });

  it('checks required, minimum and maximum on blur and writes only a valid value', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const input = within(panel()).getByRole<HTMLInputElement>('textbox', { name: 'Time limit (seconds)' });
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
    await userEvent.click(within(panel()).getByRole('checkbox', { name: 'Required' }));
    expect(node('greet')).toMatchObject({ required: true });
    await userEvent.selectOptions(within(panel()).getByRole('combobox', { name: 'mood' }), 'brisk');
    expect(node('greet')).toMatchObject({ mood: 'brisk' });
  });
});

describe('Inspector typed editors', () => {
  const pick = { kind: 'node', id: 'lost_card' } as const;
  const optionsGraph = (options: Record<string, string[]>): FlowGraph => ({
    schema: 1, flow: 'f', description: '', start: 'ask',
    nodes: [{ id: 'ask', type: 'collect', prompt: 'Which?', slot: 'card', options }, { id: 'bye', type: 'end', outcome: 'resolved' }],
    edges: [],
  });

  it('shows friendly labels with the raw key beside them, hidden from the accessible name', () => {
    render(<Harness graph={lostCardV5} start={pick} />);
    const p = within(panel());
    const turns = p.getByRole('textbox', { name: 'Turn limit' });
    const key = p.getByText('max_turns', { selector: '.flows-key' });
    expect(key.getAttribute('aria-hidden')).toBe('true');
    expect(key.closest('label')).toBe(document.querySelector(`label[for="${turns.id}"]`));
    expect(p.getByText('Between 1 and 500.')).toBeTruthy();
  });

  it('lists the agent tools first with a state pill and a counter, and unticking keeps the order', async () => {
    render(<Harness graph={lostCardV5} start={pick} />);
    const p = within(panel());
    const mine = within(p.getByRole('group', { name: "This agent's tools" }));
    expect(mine.getAllByRole('checkbox').map((c) => c.getAttribute('id') && document.querySelector(`label[for="${c.id}"]`)?.textContent)).toEqual(['List cards', 'Recall memory', 'Request freeze']);
    const row = mine.getByRole('checkbox', { name: 'Request freeze' }).closest<HTMLElement>('.flows-tool');
    expect(row && within(row).getByText('changes state')).toBeTruthy();
    const other = within(p.getByRole('group', { name: 'Other tools' }));
    expect(other.getByRole('checkbox', { name: 'Order replacement card' })).toBeTruthy();
    expect(p.getByText('4 of 12')).toBeTruthy();
    await userEvent.click(mine.getByRole('checkbox', { name: 'List cards' }));
    expect(node('lost_card')).toMatchObject({ tools: ['request_freeze', 'order_replacement_card', 'recall_memory'] });
    expect(p.getByText('3 of 12')).toBeTruthy();
    expect(p.queryByRole('textbox', { name: 'lines' })).toBeNull();
  });

  it('keeps a tool the catalogue lacks ticked, and an empty list stays empty', async () => {
    const g: FlowGraph = { ...lostCardV5, nodes: lostCardV5.nodes.map((n) => (n.id === 'lost_card' ? { ...n, tools: ['gone_tool'] } : n)) };
    render(<Harness graph={g} start={pick} />);
    const box = within(panel()).getByRole<HTMLInputElement>('checkbox', { name: 'gone_tool (not in the catalogue)' });
    expect(box.checked).toBe(true);
    await userEvent.click(box);
    expect(node('lost_card')).toMatchObject({ tools: [] });
  });

  it('stops at the tool limit and says why', async () => {
    const g: FlowGraph = { ...lostCardV5, nodes: lostCardV5.nodes.map((n) => (n.id === 'lost_card' ? { ...n, tools: ['list_cards'] } : n)) };
    const cat: Catalogue = { ...fixtureCatalogue, stepTypes: fixtureCatalogue.stepTypes.map((t) => (t.type === 'agent' ? { ...t, fields: t.fields.map((f) => (f.name === 'tools' ? { ...f, max: 1 } : f)) } : t)) };
    render(<Harness graph={g} catalogue={cat} start={pick} />);
    await userEvent.click(within(panel()).getByRole('checkbox', { name: 'Recall memory' }));
    expect(within(panel()).getByText('At most 1 tools. Untick one first.')).toBeTruthy();
    expect(node('lost_card')).toMatchObject({ tools: ['list_cards'] });
  });

  it('edits options as rows and writes only a valid set', async () => {
    render(<Harness graph={optionsGraph({ yes: ['yes'], no: ['no'] })} start={{ kind: 'node', id: 'ask' }} />);
    const p = within(panel());
    expect(p.getByRole('textbox', { name: 'Option 1 label' })).toBeTruthy();
    await userEvent.type(p.getByRole('textbox', { name: 'Phrases for yes' }), 'sure{Enter}');
    expect(node('ask')).toMatchObject({ options: { yes: ['yes', 'sure'], no: ['no'] } });
    await userEvent.click(p.getByRole('button', { name: 'Remove option no' }));
    expect(p.getByText('Add at least 2 options.')).toBeTruthy();
    expect(node('ask')).toMatchObject({ options: { yes: ['yes', 'sure'], no: ['no'] } });
    await userEvent.click(p.getByRole('button', { name: 'Add option' }));
    await userEvent.type(p.getByRole('textbox', { name: 'Option 2 label' }), 'maybe');
    await userEvent.tab();
    expect(p.getByText('Each option needs 1 to 6 phrases.')).toBeTruthy();
    await userEvent.type(p.getByRole('textbox', { name: 'Phrases for maybe' }), 'perhaps{Enter}');
    expect(p.queryByText('Each option needs 1 to 6 phrases.')).toBeNull();
    expect(node('ask')).toMatchObject({ options: { yes: ['yes', 'sure'], maybe: ['perhaps'] } });
  });

  it('refuses a repeated option label', async () => {
    render(<Harness graph={optionsGraph({ yes: ['yes'], no: ['no'] })} start={{ kind: 'node', id: 'ask' }} />);
    const p = within(panel());
    const second = p.getByRole('textbox', { name: 'Option 2 label' });
    await userEvent.clear(second);
    await userEvent.type(second, 'Yes');
    await userEvent.tab();
    expect(p.getByText('Two options have the same label.')).toBeTruthy();
    expect(node('ask')).toMatchObject({ options: { yes: ['yes'], no: ['no'] } });
  });

  it('keeps typed controls focusable and unchanged when read only, tied to the reason', async () => {
    render(<Harness graph={lostCardV5} reason="No permission" start={pick} />);
    const p = within(panel());
    const box = p.getByRole<HTMLInputElement>('checkbox', { name: 'List cards' });
    expect(box.getAttribute('aria-disabled')).toBe('true');
    expect(box.disabled).toBe(false);
    box.focus();
    expect(document.activeElement).toBe(box);
    const reason = document.getElementById(box.getAttribute('aria-describedby')?.split(' ').at(-1) ?? '');
    expect(reason?.textContent).toContain('No permission');
    await userEvent.click(box);
    expect(box.checked).toBe(true);
    expect(node('lost_card')).toMatchObject({ tools: ['list_cards', 'request_freeze', 'order_replacement_card', 'recall_memory'] });
    expect(p.getByRole<HTMLInputElement>('textbox', { name: 'Turn limit' }).disabled).toBe(true);
  });

  it('ignores typing and shows no add or remove buttons in read-only options', async () => {
    render(<Harness graph={optionsGraph({ yes: ['yes'], no: ['no'] })} reason="No permission" start={{ kind: 'node', id: 'ask' }} />);
    const p = within(panel());
    const phrase = p.getByRole('textbox', { name: 'Phrases for yes' });
    expect(phrase.getAttribute('aria-disabled')).toBe('true');
    await userEvent.type(phrase, 'sure{Enter}');
    expect(node('ask')).toMatchObject({ options: { yes: ['yes'], no: ['no'] } });
    expect(p.queryByRole('button', { name: 'Add option' })).toBeNull();
    expect(p.queryByRole('button', { name: 'Remove option no' })).toBeNull();
  });

  it('ties the tool limit message to the checkbox, announces it and marks it invalid', async () => {
    const g: FlowGraph = { ...lostCardV5, nodes: lostCardV5.nodes.map((n) => (n.id === 'lost_card' ? { ...n, tools: ['list_cards'] } : n)) };
    const cat: Catalogue = { ...fixtureCatalogue, stepTypes: fixtureCatalogue.stepTypes.map((t) => (t.type === 'agent' ? { ...t, fields: t.fields.map((f) => (f.name === 'tools' ? { ...f, max: 1 } : f)) } : t)) };
    render(<Harness graph={g} catalogue={cat} start={pick} />);
    const p = within(panel());
    const box = p.getByRole('checkbox', { name: 'Recall memory' });
    await userEvent.click(box);
    const alert = p.getByRole('alert');
    expect(alert.textContent).toBe('At most 1 tools. Untick one first.');
    expect(box.getAttribute('aria-invalid')).toBe('true');
    const described = (box.getAttribute('aria-describedby') ?? '').split(' ').map((i) => document.getElementById(i)?.textContent);
    expect(described).toEqual(['1 of 1', 'At most 1 tools. Untick one first.']);
  });

  it('ties an options error to its field, and flags an empty label inline on blur', async () => {
    render(<Harness graph={optionsGraph({ yes: ['yes'], no: ['no'] })} start={{ kind: 'node', id: 'ask' }} />);
    const p = within(panel());
    await userEvent.click(p.getByRole('button', { name: 'Add option' }));
    const fresh = p.getByRole('textbox', { name: 'Option 3 label' });
    expect(document.activeElement).toBe(fresh);
    await userEvent.tab();
    const alert = p.getByRole('alert');
    expect(alert.textContent).toBe('Give every option a label.');
    expect(fresh.getAttribute('aria-invalid')).toBe('true');
    expect(document.getElementById(fresh.getAttribute('aria-describedby') ?? '')).toBe(alert);
    expect(p.getByText('Not saved yet. Complete every option to save.')).toBeTruthy();
    expect(p.getByRole('textbox', { name: 'Option 1 label' }).getAttribute('aria-invalid')).toBeNull();
  });

  it('keeps row state when a middle row is removed', async () => {
    render(<Harness graph={optionsGraph({ a: ['1'], b: ['2'], c: ['3'] })} start={{ kind: 'node', id: 'ask' }} />);
    const p = within(panel());
    const typed = p.getByRole<HTMLInputElement>('textbox', { name: 'Phrases for c' });
    await userEvent.click(p.getByRole('button', { name: 'Remove option b' }));
    expect(p.getByRole<HTMLInputElement>('textbox', { name: 'Phrases for c' })).toBe(typed);
    expect(node('ask')).toMatchObject({ options: { a: ['1'], c: ['3'] } });
  });

  it('does not add typed text when the blur is a click on a chip remove button', async () => {
    render(<Harness graph={optionsGraph({ yes: ['yes', 'sure'], no: ['no'] })} start={{ kind: 'node', id: 'ask' }} />);
    const p = within(panel());
    await userEvent.type(p.getByRole('textbox', { name: 'Phrases for yes' }), 'maybe');
    await userEvent.click(p.getByRole('button', { name: 'Remove sure' }));
    expect(node('ask')).toMatchObject({ options: { yes: ['yes'], no: ['no'] } });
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
    expect(p.getAllByRole('group', { name: /to bye$/ })).toHaveLength(2);
    await userEvent.click(p.getByRole('button', { name: 'Delete edge ok to bye' }));
    expect(graphOut().edges).toHaveLength(1);
    await userEvent.click(within(screen.getByRole('tree')).getByText('bye, End'));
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
    expect(p.getByRole<HTMLInputElement>('textbox', { name: 'Time limit (seconds)' }).disabled).toBe(true);
    expect(p.getAllByRole<HTMLSelectElement>('combobox', { name: 'Line' })[0]?.disabled).toBe(true);
    expect(p.getByRole<HTMLInputElement>('checkbox', { name: 'Required' }).disabled).toBe(true);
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
    expect(rows().map((r) => r.textContent)).toEqual(expect.arrayContaining([expect.stringContaining('greet, Say')]));
    expect(rows()[0]?.textContent).toContain('greet, Say');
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
    await userEvent.click(within(screen.getByRole('tree')).getByText('greet, Say'));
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
