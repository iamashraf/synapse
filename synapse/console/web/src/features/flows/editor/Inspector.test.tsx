import { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { Catalogue, FlowGraph } from '@/api';
import { fixtureCatalogue, fixtureFlowVersion } from '@/api/fixtures/data';
import { lostCardV5 } from '@/api/fixtures/lostCardLine';
import catalogueCapture from '@/api/gatewayShapes/catalogue.json?raw';
import { parseCatalogue, parseFlowGraph } from '@/api/schemas';
import { Inspector, type InspectorEdit, type InspectorTab } from './Inspector';
import { StepList } from './StepList';
import { useFlowEditor } from './useFlowEditor';
import { pickOption } from '@/test/pick';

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
  const [tab, setTab] = useState<InspectorTab>('parameters');
  const edit: InspectorEdit | undefined = reason === undefined ? { updateNode: ed.updateNode, editGraph: ed.editGraph, updateEdge: ed.updateEdge, setStart: ed.setStart, remove: ed.remove, removeEdge: ed.removeEdge } : undefined;
  const selection = ed.state.selection.kind === null && start ? start : ed.state.selection;
  return (
    <>
      <button type="button" onClick={() => { if (start) ed.select(start); }}>pick</button>
      <StepList graph={ed.state.graph} selection={selection} onSelect={ed.select} onDelete={reason === undefined ? ed.remove : undefined} />
      <Inspector graph={ed.state.graph} catalogue={catalogue} selection={selection} select={ed.select} edit={edit} reason={reason} tab={tab} onTab={setTab} connect={reason === undefined ? ed.connect : undefined} />
      <pre data-testid="graph">{JSON.stringify(ed.state.graph)}</pre>
    </>
  );
}
const graphOut = () => parseFlowGraph(JSON.parse(screen.getByTestId('graph').textContent));
/** The custom-event option has a NUL in its value, which no selector can match, so it is picked by its label. */
const pickLabel = async (trigger: HTMLElement, name: string) => {
  const user = userEvent.setup();
  await user.click(trigger);
  await user.click(await screen.findByRole('option', { name }));
};
const optionLabels = async (trigger: HTMLElement) => {
  await userEvent.click(trigger);
  const labels = within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.textContent);
  await userEvent.keyboard('{Escape}');
  return labels;
};
const panel = (name = 'Step settings') => screen.getByRole('complementary', { name });
const node = (id: string) => graphOut().nodes.find((n) => n.id === id);

describe('Inspector fields', () => {
  it('renders a control per catalogue kind and a read-only JSON for the rest', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const p = within(panel());
    expect(p.getByRole('combobox', { name: 'Line' }).textContent).toBe('Hello');
    const timeout = p.getByRole<HTMLInputElement>('textbox', { name: 'Time limit (seconds)' });
    expect(timeout.inputMode).toBe('numeric');
    expect(p.getByText('Between 5 and 120.')).toBeTruthy();
    expect(p.getByRole('checkbox', { name: 'Required' })).toBeTruthy();
    expect(await optionLabels(p.getByRole('combobox', { name: 'mood' }))).toEqual(['(none)', 'calm', 'brisk']);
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
    expect(within(panel()).getByText('Changes data. The guard check applies.')).toBeTruthy();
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
    await pickOption(userEvent.setup(), within(panel()).getByRole('combobox', { name: 'mood' }), 'brisk');
    expect(node('greet')).toMatchObject({ mood: 'brisk' });
  });
});

describe('Inspector typed editors', () => {
  const pick = { kind: 'node', id: 'lost_card' } as const;

  it('edits the goal of an agent step from the gateway catalogue, and clearing it removes the key', async () => {
    render(<Harness graph={lostCardV5} catalogue={parseCatalogue(JSON.parse(catalogueCapture))} start={pick} />);
    const goal = within(panel()).getByRole('textbox', { name: 'Goal' });
    await userEvent.type(goal, 'Freeze the lost card.');
    await userEvent.tab();
    expect(node('lost_card')).toMatchObject({ goal: 'Freeze the lost card.' });
    fireEvent.change(goal, { target: { value: 'x'.repeat(201) } });
    fireEvent.blur(goal);
    expect(within(panel()).getByText('At most 200 characters.')).toBeTruthy();
    expect(node('lost_card')).toMatchObject({ goal: 'Freeze the lost card.' });
    await userEvent.clear(goal);
    await userEvent.tab();
    expect(node('lost_card')).not.toHaveProperty('goal');
  });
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
    expect(row && within(row).getByText('Changes data')).toBeTruthy();
    const other = within(p.getByRole('group', { name: 'Account actions' }));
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
    expect(p.getByRole<HTMLInputElement>('textbox', { name: 'Turn limit' }).getAttribute('aria-disabled')).toBe('true');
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

  it('says so when an AI step has no known agent, instead of dropping the agent group silently', () => {
    const g: FlowGraph = { ...lostCardV5, nodes: lostCardV5.nodes.map((n) => (n.id === 'lost_card' ? { ...n, agent: 'nobody' } : n)) };
    render(<Harness graph={g} start={pick} />);
    expect(within(panel()).getByText(/Choose an agent to see its own tools first/)).toBeTruthy();
  });

  it('does not say "choose an agent" for a known agent that has no tools of its own', () => {
    const cat: Catalogue = { ...fixtureCatalogue, agents: fixtureCatalogue.agents.map((a) => (a.id === 'lost_card' ? { ...a, tools: [] } : a)) };
    render(<Harness graph={lostCardV5} catalogue={cat} start={pick} />);
    expect(within(panel()).queryByText(/Choose an agent to see its own tools first/)).toBeNull();
  });

  it('clears the tool limit message when the list is no longer full', async () => {
    const g: FlowGraph = { ...lostCardV5, nodes: lostCardV5.nodes.map((n) => (n.id === 'lost_card' ? { ...n, tools: ['list_cards'] } : n)) };
    const cat: Catalogue = { ...fixtureCatalogue, stepTypes: fixtureCatalogue.stepTypes.map((t) => (t.type === 'agent' ? { ...t, fields: t.fields.map((f) => (f.name === 'tools' ? { ...f, max: 1 } : f)) } : t)) };
    render(<Harness graph={g} catalogue={cat} start={pick} />);
    const p = within(panel());
    await userEvent.click(p.getByRole('checkbox', { name: 'Recall memory' }));
    expect(p.getByRole('alert')).toBeTruthy();
    await userEvent.click(p.getByRole('checkbox', { name: 'List cards' }));
    expect(p.queryByRole('alert')).toBeNull();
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

  it('keeps an invalid options draft when another step is selected and back', async () => {
    render(<Harness graph={optionsGraph({ yes: ['yes'], no: ['no'] })} start={{ kind: 'node', id: 'ask' }} />);
    await userEvent.click(within(panel()).getByRole('button', { name: 'Add option' }));
    await userEvent.tab();
    const tree = within(screen.getByRole('tree'));
    const other = tree.getAllByRole('treeitem').find((i) => !i.textContent.startsWith('ask,'));
    await userEvent.click(other ?? document.body);
    await userEvent.click(tree.getByText(/^ask,/));
    const p = within(panel());
    expect(p.getByRole('textbox', { name: 'Option 3 label' })).toBeTruthy();
    expect(p.getByRole('alert').textContent).toBe('Give every option a label.');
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

describe('Inspector header and tabs', () => {
  it('shows icon, step id, type and validity, a Step actions menu, and no bottom action row', async () => {
    render(<Harness graph={lostCardV5} start={{ kind: 'node', id: 'freeze_confirm' }} />);
    const p = within(panel());
    expect(p.getByText('freeze_confirm', { selector: '.flows-inspector-title' })).toBeTruthy();
    expect(p.getByText('Confirm')).toBeTruthy();
    expect(p.queryByRole('button', { name: 'Make start step' })).toBeNull();
    await userEvent.click(p.getByRole('button', { name: 'Step actions' }));
    const menu = within(await screen.findByRole('menu', { name: 'Step actions' }));
    expect(menu.getAllByRole('menuitem').map((i) => i.textContent)).toEqual(['Make start step', 'Delete step']);
    await userEvent.keyboard('{Escape}');
    expect(p.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(p.getByRole('button', { name: 'Step actions' }));
  });

  it('switches Parameters and Connections in a group named Step panel', async () => {
    render(<Harness graph={lostCardV5} start={{ kind: 'node', id: 'freeze_confirm' }} />);
    const p = within(panel());
    const tabs = within(p.getByRole('tablist', { name: 'Step panel' }));
    expect(tabs.getByRole('tab', { name: 'Parameters' }).getAttribute('aria-selected')).toBe('true');
    expect(p.queryByRole('group', { name: 'yes to freeze' })).toBeNull();
    await userEvent.click(tabs.getByRole('tab', { name: 'Connections' }));
    expect(p.getByRole('group', { name: 'yes to freeze' })).toBeTruthy();
    expect(p.queryByRole('combobox', { name: 'Line' })).toBeNull();
  });

  it('has a tab panel that the selected tab controls and that is named by it', () => {
    render(<Harness graph={lostCardV5} start={{ kind: 'node', id: 'freeze_confirm' }} />);
    const tab = within(panel()).getByRole('tab', { name: 'Parameters' });
    const tabpanel = within(panel()).getByRole('tabpanel', { name: 'Parameters' });
    expect(tab.getAttribute('aria-controls')).toBe(tabpanel.id);
  });

  it('deletes the step, not the edge, when an edge is the selection', async () => {
    render(<Harness graph={lostCardV5} start={{ kind: 'edge', id: 'freeze_confirm:no:lost_card' }} />);
    await userEvent.click(within(panel()).getByRole('button', { name: 'Step actions' }));
    await userEvent.click(within(await screen.findByRole('menu')).getByRole('menuitem', { name: 'Delete step' }));
    expect(graphOut().nodes.some((n) => n.id === 'freeze_confirm')).toBe(false);
  });

  it('makes another step the start from the menu, and disables the start step actions with a reason', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const menuOf = async () => { await userEvent.click(within(panel()).getByRole('button', { name: 'Step actions' })); return within(await screen.findByRole('menu')); };
    let menu = await menuOf();
    const del = menu.getByRole('menuitem', { name: 'Delete step' });
    expect(del.getAttribute('aria-disabled')).toBe('true');
    expect(menu.getByText('The start step cannot be deleted. Make another step the start first.')).toBeTruthy();
    expect(menu.getByText('This is the start step.')).toBeTruthy();
    fireEvent.click(del);
    expect(graphOut().nodes).toHaveLength(2);
    await userEvent.keyboard('{Escape}');
    await userEvent.click(within(screen.getByRole('tree')).getByText('bye, End'));
    menu = await menuOf();
    await userEvent.click(menu.getByRole('menuitem', { name: 'Make start step' }));
    expect(graphOut().start).toBe('bye');
  });

  it('shows the same reason on both actions when read only, and clicks change nothing', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} reason="No permission" start={{ kind: 'node', id: 'greet' }} />);
    await userEvent.click(within(panel()).getByRole('button', { name: 'Step actions' }));
    const menu = within(await screen.findByRole('menu'));
    for (const name of ['Make start step', 'Delete step']) {
      expect(menu.getByRole('menuitem', { name }).getAttribute('aria-disabled')).toBe('true');
      fireEvent.click(menu.getByRole('menuitem', { name }));
    }
    expect(menu.getAllByText('Settings are read only. No permission')).toHaveLength(2);
    expect(graphOut()).toEqual(sayGraph());
  });
});

describe('Inspector connections', () => {
  const freeze = { kind: 'node', id: 'freeze_confirm' } as const;
  const open = async () => { await userEvent.click(within(panel()).getByRole('tab', { name: 'Connections' })); return within(panel()); };

  it('shows one row per outgoing edge with its event, target, line and a delete button', async () => {
    render(<Harness graph={lostCardV5} start={freeze} />);
    const p = await open();
    expect(p.getAllByRole('group', { name: /^(yes|no|unclear|failed|timeout) to / })).toHaveLength(5);
    const no = within(p.getByRole('group', { name: 'no to lost_card' }));
    expect(no.getByRole('combobox', { name: 'Event' }).textContent).toBe('No');
    expect(no.getByText('no', { selector: '.flows-key' }).getAttribute('aria-hidden')).toBe('true');
    expect(no.getByRole('combobox', { name: 'Goes to' }).textContent).toBe('lost_card');
    expect(no.getByRole('combobox', { name: 'Says' }).textContent).toBe('Freeze not confirmed');
    expect(no.getByText("Okay, I haven't frozen anything. What would you like to do?")).toBeTruthy();
    expect(no.getByRole('button', { name: 'Delete edge no to lost_card' })).toBeTruthy();
  });

  it('moves an edge with Goes to, keeping focus on the control', async () => {
    render(<Harness graph={lostCardV5} start={freeze} />);
    const p = await open();
    const goes = within(p.getByRole('group', { name: 'no to lost_card' })).getByRole('combobox', { name: 'Goes to' });
    await pickOption(userEvent.setup(), goes, 'human');
    expect(graphOut().edges.find((e) => e.from === 'freeze_confirm' && e.event === 'no')).toMatchObject({ to: 'human' });
    expect(document.activeElement).toBe(goes);
  });

  it('limits the event to the catalogue events of the step type, and refuses one that is taken', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'edge', id: 'greet:ok:bye' }} />);
    const p = within(panel());
    const select = within(p.getByRole('group', { name: 'ok to bye' })).getByRole('combobox', { name: 'Event' });
    expect(await optionLabels(select)).toEqual(['Done', 'Timed out', 'Other event']);
    await pickOption(userEvent.setup(), select, 'timeout');
    expect(graphOut().edges[0]).toMatchObject({ event: 'timeout' });
    expect(document.activeElement).toBe(select);
  });

  it('takes a prefixed event as an input that must keep the prefix', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'edge', id: 'greet:choice_a:bye' }} />);
    const row = within(within(panel()).getByRole('group', { name: 'choice_a to bye' }));
    await pickLabel(row.getByRole('combobox', { name: 'Event' }), 'Other event');
    const input = row.getByRole('textbox', { name: 'Other event' });
    expect(row.getByText('Starts with choice_')).toBeTruthy();
    await userEvent.clear(input);
    await userEvent.type(input, 'nope');
    await userEvent.tab();
    expect(row.getByText('Must start with choice_ and continue.')).toBeTruthy();
    await userEvent.clear(input);
    await userEvent.type(input, 'choice_b');
    await userEvent.tab();
    expect(graphOut().edges[1]).toMatchObject({ event: 'choice_b' });
  });

  it('shows the fixed text of the edge line, changes it, and clears it', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'edge', id: 'greet:choice_a:bye' }} />);
    const row = within(within(panel()).getByRole('group', { name: 'choice_a to bye' }));
    expect(row.getAllByText(/<b>Welcome<\/b> to the bank/).length).toBeGreaterThan(0);
    await pickOption(userEvent.setup(), row.getByRole('combobox', { name: 'Says' }), '');
    expect(graphOut().edges[1]?.line).toBeUndefined();
  });

  it('marks the row of an edge that has an issue, with a word', () => {
    const issues = { 'greet:ok:bye': [{ severity: 'error' as const, code: 'x', message: 'Nothing follows.' }] };
    const ed = { updateNode: () => undefined, editGraph: () => undefined, updateEdge: () => undefined, setStart: () => undefined, remove: () => undefined, removeEdge: () => undefined };
    const g = sayGraph();
    render(<Inspector graph={g} catalogue={real} selection={{ kind: 'node', id: 'greet' }} select={() => undefined} edit={ed} reason={undefined} tab="connections" onTab={() => undefined} issues={issues} />);
    const row = within(screen.getByRole('group', { name: 'ok to bye' }));
    expect(row.getByText('Error')).toBeTruthy();
    expect(row.getByText('Nothing follows.')).toBeTruthy();
    expect(within(screen.getByRole('group', { name: 'choice_a to bye' })).queryByText('Error')).toBeNull();
  });

  it('refuses a 13th outcome in the form, with the limit and what to do', async () => {
    const connect = vi.fn();
    const ed = { updateNode: () => undefined, editGraph: () => undefined, updateEdge: () => undefined, setStart: () => undefined, remove: () => undefined, removeEdge: () => undefined };
    const g = sayGraph();
    const many = { ...g, edges: [...g.edges.filter((e) => e.from !== 'greet'), ...Array.from({ length: 12 }, (_, i) => ({ from: 'greet', event: `choice_${String(i)}`, to: 'bye' }))] };
    render(<Inspector graph={many} catalogue={real} selection={{ kind: 'node', id: 'greet' }} select={() => undefined} edit={ed} reason={undefined} tab="connections" onTab={() => undefined} connect={connect} />);
    await userEvent.click(screen.getByRole('button', { name: 'Add connection' }));
    const form = within(screen.getByRole('form', { name: 'Connect this step' }));
    await userEvent.click(form.getByRole('button', { name: 'Add connection' }));
    expect(screen.getByText('A step can have 12 outcomes at most. Delete one first.')).toBeTruthy();
    expect(connect).not.toHaveBeenCalled();
  });

  it('adds a connection with a named event, from a form with Target step and Event', async () => {
    const connect = vi.fn();
    const ed = { updateNode: () => undefined, editGraph: () => undefined, updateEdge: () => undefined, setStart: () => undefined, remove: () => undefined, removeEdge: () => undefined };
    render(<Inspector graph={sayGraph()} catalogue={real} selection={{ kind: 'node', id: 'greet' }} select={() => undefined} edit={ed} reason={undefined} tab="connections" onTab={() => undefined} connect={connect} />);
    await userEvent.click(screen.getByRole('button', { name: 'Add connection' }));
    const form = screen.getByRole('form', { name: 'Connect this step' });
    expect(document.activeElement).toBe(within(form).getByRole('combobox', { name: 'Target step' }));
    expect(await optionLabels(within(form).getByRole('combobox', { name: 'Event' }))).toEqual(['Timed out', 'Other event']);
    await pickOption(userEvent.setup(), within(form).getByRole('combobox', { name: 'Target step' }), 'bye');
    await userEvent.click(within(form).getByRole('button', { name: 'Add connection' }));
    expect(connect).toHaveBeenCalledWith('greet', 'bye', 'timeout');
  });

  it('offers the optional over_limit edge on an agent step only, with a plain hint', async () => {
    const ed = { updateNode: () => undefined, editGraph: () => undefined, updateEdge: () => undefined, setStart: () => undefined, remove: () => undefined, removeEdge: () => undefined };
    const connect = vi.fn();
    const g: FlowGraph = { ...lostCardV5, edges: lostCardV5.edges.filter((e) => !(e.from === 'lost_card' && e.event === 'timeout')) };
    render(<Inspector graph={g} catalogue={fixtureCatalogue} selection={{ kind: 'node', id: 'lost_card' }} select={() => undefined} edit={ed} reason={undefined} tab="connections" onTab={() => undefined} connect={connect} />);
    await userEvent.click(screen.getByRole('button', { name: 'Add connection' }));
    const form = within(screen.getByRole('form', { name: 'Connect this step' }));
    const event = form.getByRole('combobox', { name: 'Event' });
    expect(await optionLabels(event)).toContain('Tool result over its limit');
    await pickLabel(event, 'Tool result over its limit');
    expect(form.getByText(/Taken when a tool result goes over the limit/)).toBeTruthy();
    await userEvent.click(form.getByRole('button', { name: 'Add connection' }));
    expect(connect).toHaveBeenCalledWith('lost_card', expect.any(String), 'over_limit');
  });

  it('does not offer over_limit on a step that is not an agent', async () => {
    const ed = { updateNode: () => undefined, editGraph: () => undefined, updateEdge: () => undefined, setStart: () => undefined, remove: () => undefined, removeEdge: () => undefined };
    render(<Inspector graph={sayGraph()} catalogue={real} selection={{ kind: 'node', id: 'greet' }} select={() => undefined} edit={ed} reason={undefined} tab="connections" onTab={() => undefined} connect={() => undefined} />);
    await userEvent.click(screen.getByRole('button', { name: 'Add connection' }));
    expect(await optionLabels(within(screen.getByRole('form', { name: 'Connect this step' })).getByRole('combobox', { name: 'Event' }))).not.toContain('Tool result over its limit');
  });

  it('shows the friendly event with its raw key beside it, and gives each blocked add its own reason', async () => {
    const ed = { updateNode: () => undefined, editGraph: () => undefined, updateEdge: () => undefined, setStart: () => undefined, remove: () => undefined, removeEdge: () => undefined };
    render(<Inspector graph={sayGraph()} catalogue={real} selection={{ kind: 'node', id: 'greet' }} select={() => undefined} edit={ed} reason={undefined} tab="connections" onTab={() => undefined} connect={() => undefined} />);
    await userEvent.click(screen.getByRole('button', { name: 'Add connection' }));
    const form = within(screen.getByRole('form', { name: 'Connect this step' }));
    expect(form.getByText('timeout', { selector: '.flows-key' }).getAttribute('aria-hidden')).toBe('true');
    await pickLabel(form.getByRole('combobox', { name: 'Event' }), 'Other event');
    expect(form.getByRole('button', { name: 'Add connection' }).getAttribute('aria-disabled')).toBe('true');
    expect(form.getByText('Type the event first.')).toBeTruthy();
  });

  it('says every event is used when a step with no prefixes has none left', async () => {
    const g: FlowGraph = { ...sayGraph(), nodes: [{ id: 'greet', type: 'say', line: 'HELLO', timeout_s: 20 }, { id: 'bye', type: 'end', outcome: 'resolved' }], edges: [] };
    const cat: Catalogue = { ...real, stepTypes: real.stepTypes.map((t) => (t.type === 'say' ? { ...t, events: { fixed: [], prefixes: [] } } : t)) };
    const ed = { updateNode: () => undefined, editGraph: () => undefined, updateEdge: () => undefined, setStart: () => undefined, remove: () => undefined, removeEdge: () => undefined };
    render(<Inspector graph={g} catalogue={cat} selection={{ kind: 'node', id: 'greet' }} select={() => undefined} edit={ed} reason={undefined} tab="connections" onTab={() => undefined} connect={() => undefined} />);
    await userEvent.click(screen.getByRole('button', { name: 'Add connection' }));
    expect(screen.getByText('Every event of this step already has an edge.')).toBeTruthy();
    expect(screen.queryByText(/Choose Other event/)).toBeNull();
  });

  it('does not carry a deleted row draft into the row that takes its place', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const p = await open();
    await pickLabel(within(p.getByRole('group', { name: 'ok to bye' })).getByRole('combobox', { name: 'Event' }), 'Other event');
    expect(p.getByRole('textbox', { name: 'Other event' })).toBeTruthy();
    await userEvent.click(p.getByRole('button', { name: 'Delete edge ok to bye' }));
    expect(within(panel()).queryByRole('textbox', { name: 'Other event' })).toBeNull();
  });

  it('opens the form on the dragged target with focus on Event', () => {
    const ed = { updateNode: () => undefined, editGraph: () => undefined, updateEdge: () => undefined, setStart: () => undefined, remove: () => undefined, removeEdge: () => undefined };
    render(<Inspector graph={sayGraph()} catalogue={real} selection={{ kind: 'node', id: 'greet' }} select={() => undefined} edit={ed} reason={undefined} tab="connections" onTab={() => undefined} connect={() => undefined} pendingTarget="bye" />);
    const form = screen.getByRole('form', { name: 'Connect this step' });
    expect(within(form).getByRole('combobox', { name: 'Target step' }).textContent).toBe('bye');
    expect(document.activeElement).toBe(within(form).getByRole('combobox', { name: 'Event' }));
  });

  it('lists the steps that lead here as read-only text, deletes an edge, and keeps the step selected', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} start={{ kind: 'node', id: 'greet' }} />);
    const p = await open();
    expect(p.getAllByRole('group', { name: /to bye$/ })).toHaveLength(2);
    await userEvent.click(p.getByRole('button', { name: 'Delete edge ok to bye' }));
    expect(graphOut().edges).toHaveLength(1);
    expect(panel().contains(document.activeElement)).toBe(true);
    await userEvent.click(within(screen.getByRole('tree')).getByText('bye, End'));
    await userEvent.click(within(panel()).getByRole('tab', { name: 'Connections' }));
    const from = within(panel()).getByRole('group', { name: 'Comes from' });
    expect(within(from).getByText('choice_a from greet')).toBeTruthy();
  });

  it('shows disabled controls and a reason when read only, and no click changes the graph', async () => {
    render(<Harness graph={sayGraph()} catalogue={real} reason="No permission" start={{ kind: 'node', id: 'greet' }} />);
    const p = within(panel());
    expect(p.getAllByText('Settings are read only. No permission').length).toBeGreaterThan(0);
    expect(p.getByRole<HTMLInputElement>('textbox', { name: 'Time limit (seconds)' }).getAttribute('aria-disabled')).toBe('true');
    expect(p.getByRole<HTMLSelectElement>('combobox', { name: 'Line' }).getAttribute('aria-disabled')).toBe('true');
    expect(p.getByRole<HTMLInputElement>('checkbox', { name: 'Required' }).getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(p.getByRole('tab', { name: 'Connections' }));
    const del = p.getByRole('button', { name: 'Delete edge ok to bye' });
    expect(del.getAttribute('aria-disabled')).toBe('true');
    fireEvent.click(del);
    expect(within(p.getByRole('group', { name: 'ok to bye' })).getByRole<HTMLSelectElement>('combobox', { name: 'Goes to' }).getAttribute('aria-disabled')).toBe('true');
    expect(p.queryByRole('button', { name: 'Add connection' })).toBeNull();
    expect(graphOut()).toEqual(sayGraph());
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
    expect(within(panel()).getByRole('group', { name: 'ok to bye' })).toBeTruthy();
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
});

function act0(row: HTMLElement | undefined) {
  if (!row) throw new Error('no row');
  row.focus();
}
