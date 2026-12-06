import { useState } from 'react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import type { FlowGraph, FlowIssue } from '@/api';
import { fixtureFlowVersion } from '@/api/fixtures/data';
import { stateOf } from './flowState';
import { StatePanel } from './StatePanel';

const found = fixtureFlowVersion('card-lost', 'v002');
if (!found) throw new Error('no fixture');
const plain = found.graph;

const used: FlowGraph = {
  ...plain,
  schema: 2,
  state: { card_kind: { type: 'enum', values: ['debit', 'credit'], default: 'debit', reducer: 'last' }, spare: { type: 'bool', default: false, reducer: 'last' } },
  nodes: plain.nodes.map((n, i) => (i === 0 ? { ...n, set: { done: { card_kind: 'credit' } } } : n)),
};

let latest: FlowGraph = plain;
function Harness({ graph, readOnly = false, issues = [] }: { readonly graph: FlowGraph; readonly readOnly?: boolean; readonly issues?: readonly FlowIssue[] }) {
  const [g, setG] = useState(graph);
  const [open, setOpen] = useState<string | null>(null);
  return <StatePanel graph={g} edit={readOnly ? undefined : (next) => { latest = next; setG(next); }} reason={readOnly ? 'You are looking at v6. Open v8 to edit.' : undefined} openKey={open} onOpenKey={setOpen} issues={issues} />;
}

describe('Flow state panel', () => {
  beforeEach(() => { latest = plain; });
  it('starts empty, and declares a key through typed controls', async () => {
    render(<Harness graph={plain} />);
    expect(screen.getByText('0 of 16 keys')).toBeTruthy();
    expect(screen.getByText('No flow state yet')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
    const form = screen.getByRole('form', { name: 'New key' });
    expect(document.activeElement).toBe(within(form).getByLabelText('Name'));
    await userEvent.type(within(form).getByLabelText('Name'), 'tries');
    await userEvent.click(within(within(form).getByRole('group', { name: 'Type' })).getByRole('button', { name: 'Number' }));
    await userEvent.click(within(within(form).getByRole('group', { name: 'When a step sets it again' })).getByRole('button', { name: 'Add up' }));
    await userEvent.click(within(form).getByRole('button', { name: 'Add key' }));
    expect(latest.state).toEqual({ tries: { type: 'int', default: 0, reducer: 'add' } });
    expect(screen.getByText('1 of 16 keys')).toBeTruthy();
    expect(screen.getByRole('button', { name: /tries/ })).toBeTruthy();
  });

  it('refuses a system key name in plain words, inline, before the server', async () => {
    render(<Harness graph={plain} />);
    await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
    const name = screen.getByLabelText('Name');
    await userEvent.type(name, 'tier');
    await userEvent.tab();
    expect(name.getAttribute('aria-invalid')).toBe('true');
    expect(screen.getByText('tier is a system key: the call record owns it. Pick another name, for example card_tier.')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
    expect(latest.state).toBeUndefined();
  });

  it('a reducer that does not fit the type is disabled and says why', async () => {
    render(<Harness graph={plain} />);
    await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
    const add = within(screen.getByRole('group', { name: 'When a step sets it again' })).getByRole('button', { name: 'Add up' });
    expect(add.getAttribute('aria-disabled')).toBe('true');
    expect(add.getAttribute('aria-describedby')).toBeTruthy();
    expect(document.getElementById(add.getAttribute('aria-describedby') ?? '')?.textContent).toBe('Add up is for numbers only.');
  });

  it('a list needs two values before Add key takes it', async () => {
    render(<Harness graph={plain} />);
    await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
    await userEvent.type(screen.getByLabelText('Name'), 'card_kind');
    await userEvent.click(screen.getByRole('button', { name: 'List' }));
    await userEvent.type(screen.getByRole('textbox', { name: 'Add a value' }), 'debit{Enter}');
    await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
    expect(screen.getByText('A list needs at least 2 values.')).toBeTruthy();
    await userEvent.type(screen.getByRole('textbox', { name: 'Add a value' }), 'credit{Enter}');
    await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
    expect(latest.state).toEqual({ card_kind: { type: 'enum', values: ['debit', 'credit'], default: 'debit', reducer: 'last' } });
  });

  it('at 16 keys Add key is disabled with the reason', () => {
    const many = { ...plain, schema: 2, state: Object.fromEntries(Array.from({ length: 16 }, (_, i) => [`k${String(i)}`, { type: 'bool', default: false, reducer: 'last' }])) };
    render(<Harness graph={many} />);
    expect(screen.getByText('16 of 16 keys')).toBeTruthy();
    expect(screen.getByRole('button', { name: /Add key/ }).getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('16 keys is the limit. Delete one to add another.')).toBeTruthy();
  });

  it('opens a key in place; Escape closes it and returns focus to its row', async () => {
    render(<Harness graph={used} />);
    const row = screen.getByRole('button', { name: /card_kind/ });
    await userEvent.click(row);
    expect(row.getAttribute('aria-expanded')).toBe('true');
    expect(screen.getByRole('group', { name: 'Edit card_kind' })).toBeTruthy();
    await userEvent.click(screen.getByLabelText('Name'));
    await userEvent.keyboard('{Escape}');
    expect(row.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(row);
  });

  it('a type change resets the value to the empty value of the new type', async () => {
    render(<Harness graph={used} />);
    await userEvent.click(screen.getByRole('button', { name: /spare/ }));
    await userEvent.click(within(screen.getByRole('group', { name: 'Type' })).getByRole('button', { name: 'Number' }));
    expect(stateOf(latest)['spare']).toEqual({ type: 'int', default: 0, reducer: 'last' });
  });

  it('a rename carries the uses along', async () => {
    render(<Harness graph={used} />);
    await userEvent.click(screen.getByRole('button', { name: /card_kind/ }));
    const name = screen.getByLabelText('Name');
    await userEvent.clear(name);
    await userEvent.type(name, 'kind{Enter}');
    expect(Object.keys(stateOf(latest))).toEqual(['kind', 'spare']);
    expect(latest.nodes[0]?.['set']).toEqual({ done: { kind: 'credit' } });
  });

  it('deletes an unused key at once; a used key asks first and lists its uses', async () => {
    render(<Harness graph={used} />);
    await userEvent.click(screen.getByRole('button', { name: /spare/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Delete key…' }));
    expect(Object.keys(stateOf(latest))).toEqual(['card_kind']);
    await userEvent.click(screen.getByRole('button', { name: /card_kind/ }));
    expect(screen.getByText('Used in 1 place. You confirm first.')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Delete key…' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText(`${plain.nodes[0]?.id ?? ''}, set on done`)).toBeTruthy();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete key' }));
    expect(latest.state).toBeUndefined();
  });

  it('marks a key with a server problem and shows the plain sentence at the field', async () => {
    const bad: FlowGraph = { ...used, state: { ...used.state, tier: { type: 'bool', default: false, reducer: 'last' } } };
    render(<Harness graph={bad} issues={[{ code: 'state_key_reserved', severity: 'error', message: 'tier is a system key; pick another name', path: 'state.tier' }]} />);
    await userEvent.click(screen.getByRole('button', { name: /tier/ }));
    expect(screen.getByText('tier is a system key: the call record owns it. Pick another name, for example card_tier.')).toBeTruthy();
    expect(screen.queryByText('tier is a system key; pick another name')).toBeNull();
    expect(screen.getByLabelText('Name').getAttribute('aria-invalid')).toBe('true');
  });

  it('read only: the keys show, nothing edits, and the reason is given', async () => {
    render(<Harness graph={used} readOnly />);
    expect(screen.getByText(/You are looking at v6/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Add key' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /card_kind/ }));
    expect(screen.getByLabelText('Name').getAttribute('aria-disabled')).toBe('true');
    expect(screen.queryByRole('button', { name: 'Delete key…' })).toBeNull();
  });
});
