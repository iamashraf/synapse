import { useState } from 'react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import type { FlowGraph, JsonValue } from '@/api';
import { cardStateV1 } from '@/api/fixtures/stateFlows';
import { pickOption } from '@/test/pick';
import type { PathIssue } from './issueText';
import { initEditor, reduce } from './state';
import { SetWhen } from './SetWhen';

let latest: FlowGraph = cardStateV1;
function Harness({ graph = cardStateV1, step = 'lost_card', event = 'timeout', issues = [] }: { readonly graph?: FlowGraph; readonly step?: string; readonly event?: string; readonly issues?: readonly PathIssue[] }) {
  const [state, setState] = useState(() => initEditor(graph, null, 'k'));
  const node = state.graph.nodes.find((n) => n.id === step);
  if (!node) throw new Error('no step');
  const patch = (p: Readonly<Record<string, JsonValue>>) => { const next = reduce(state, { type: 'updateNode', id: step, patch: p }); latest = next.graph; setState(next); };
  return <SetWhen node={node} event={event} target="bye" graph={state.graph} disabled={false} issues={issues} onPatch={patch} onDeclare={(g) => { const next = reduce(state, { type: 'editGraph', graph: g, notice: null }); latest = next.graph; setState(next); }} />;
}
const nodeOf = (id: string) => latest.nodes.find((n) => n.id === id);

describe('set and routes on a connection', () => {
  beforeEach(() => { latest = cardStateV1; });

  it('reads each route as a sentence with typed controls', () => {
    render(<Harness />);
    expect(screen.getByText('Checked in order. The first that matches wins.')).toBeTruthy();
    expect(screen.getByRole('combobox', { name: 'Route 1, key' }).textContent).toContain('asked_twice');
    expect(within(screen.getByRole('group', { name: 'Route 1, value' })).getByRole('button', { name: 'Yes' }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('combobox', { name: 'Route 2, value' }).textContent).toContain('credit');
    expect(screen.getByRole('combobox', { name: 'Route 2, target step' }).textContent).toContain('handover');
    expect(screen.getByText('Otherwise go to').textContent).toContain('bye');
  });

  it('a yes route is stored bare; no is stored as eq false', async () => {
    render(<Harness />);
    await userEvent.click(within(screen.getByRole('group', { name: 'Route 1, value' })).getByRole('button', { name: 'No' }));
    expect((nodeOf('lost_card')?.['when'] as Record<string, unknown[]>)['timeout']?.[0]).toEqual({ key: 'asked_twice', to: 'human', eq: false });
    await userEvent.click(within(screen.getByRole('group', { name: 'Route 1, value' })).getByRole('button', { name: 'Yes' }));
    expect((nodeOf('lost_card')?.['when'] as Record<string, unknown[]>)['timeout']?.[0]).toEqual({ key: 'asked_twice', to: 'human' });
  });

  it('a list route picks from the declared values', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await pickOption(user, screen.getByRole('combobox', { name: 'Route 2, value' }), 'debit');
    expect((nodeOf('lost_card')?.['when'] as Record<string, unknown[]>)['timeout']?.[1]).toEqual({ key: 'card_kind', eq: 'debit', to: 'handover' });
  });

  it('moves a route with buttons, keeps focus on it and says where it went', async () => {
    render(<Harness />);
    expect(screen.getByRole('button', { name: 'Move route 1 up' }).getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: 'Move route 2 up' }));
    expect(((nodeOf('lost_card')?.['when'] as Record<string, { key: string }[]>)['timeout'] ?? []).map((r) => r.key)).toEqual(['card_kind', 'asked_twice']);
    expect(screen.getByText('Route 2 is now route 1.')).toBeTruthy();
    await new Promise((done) => { window.setTimeout(done, 0); });
    expect(document.activeElement?.getAttribute('aria-label')).toBe('Move route 1 up');
  });

  it('adds routes up to 8, then Add route says why it is off', async () => {
    render(<Harness />);
    for (let n = 0; n < 6; n += 1) await userEvent.click(screen.getByRole('button', { name: 'Add route' }));
    expect(screen.getByText('8 of 8')).toBeTruthy();
    expect(screen.getByRole('button', { name: /Add route/ }).getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('8 routes is the limit.')).toBeTruthy();
  });

  it('removing the last route removes the when field', async () => {
    render(<Harness />);
    await userEvent.click(screen.getByRole('button', { name: 'Remove route 2' }));
    await userEvent.click(screen.getByRole('button', { name: 'Remove route 1' }));
    expect('when' in (nodeOf('lost_card') ?? {})).toBe(false);
  });

  it('sets a key on the way out from a picker, with a value of its type; a key already set is offered disabled', async () => {
    const user = userEvent.setup();
    render(<Harness event="done" />);
    await user.click(screen.getByRole('combobox', { name: 'Set a key' }));
    const list = await screen.findByRole('listbox');
    expect(list.querySelector('[data-value="tries"]')).toBeTruthy();
    await user.click(list.querySelector<HTMLElement>('[data-value="card_kind"]') ?? list);
    expect((nodeOf('lost_card')?.['set'] as Record<string, unknown>)['done']).toEqual({ card_kind: 'debit' });
    await user.click(screen.getByRole('combobox', { name: 'Set a key' }));
    expect((await screen.findByRole('listbox')).querySelector('[data-value="card_kind"]')?.getAttribute('aria-disabled')).toBe('true');
  });

  const declare = async (user: ReturnType<typeof userEvent.setup>, picker: string, name: string) => {
    await user.click(screen.getByRole('combobox', { name: picker }));
    await user.click((await screen.findByRole('listbox')).querySelector<HTMLElement>('[data-value="+new"]') ?? document.body);
    const form = await screen.findByRole('form', { name: 'New key' });
    await new Promise((done) => { window.setTimeout(done, 10); });
    expect(document.activeElement).toBe(within(form).getByLabelText('Name'));
    await user.type(within(form).getByLabelText('Name'), name);
    await user.click(within(form).getByRole('button', { name: 'Declare and use' }));
  };

  it('declares a new key from the set picker and sets it', async () => {
    const user = userEvent.setup();
    render(<Harness event="done" />);
    await declare(user, 'Set a key', 'greeted');
    expect(latest.state?.['greeted']).toMatchObject({ type: 'bool' });
    expect((nodeOf('lost_card')?.['set'] as Record<string, unknown>)['done']).toEqual({ greeted: true });
    expect(screen.queryByRole('form', { name: 'New key' })).toBeNull();
  });

  it('declares a new key from a route key picker and routes on it', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await declare(user, 'Route 2, key', 'greeted');
    expect((nodeOf('lost_card')?.['when'] as Record<string, unknown[]>)['timeout']?.[1]).toEqual({ key: 'greeted', to: 'handover' });
  });

  it('Back to keys closes the form and changes nothing', async () => {
    const user = userEvent.setup();
    render(<Harness event="done" />);
    await user.click(screen.getByRole('combobox', { name: 'Set a key' }));
    await user.click((await screen.findByRole('listbox')).querySelector<HTMLElement>('[data-value="+new"]') ?? document.body);
    await user.click(await screen.findByRole('button', { name: 'Back to keys' }));
    expect(screen.queryByRole('form', { name: 'New key' })).toBeNull();
    expect(latest).toBe(cardStateV1);
    await new Promise((done) => { window.setTimeout(done, 10); });
    expect(document.activeElement?.getAttribute('aria-label')).toBe('Set a key');
  });

  it('a number that adds up says add; removing the last set removes the field for that event', async () => {
    render(<Harness />);
    expect(screen.getByText('add')).toBeTruthy();
    expect(screen.getByRole<HTMLInputElement>('textbox', { name: 'Set tries, value' }).value).toBe('1');
    await userEvent.click(screen.getByRole('button', { name: 'Remove set tries' }));
    expect('set' in (nodeOf('lost_card') ?? {})).toBe(false);
  });

  it('a number that is not whole is refused inline', async () => {
    render(<Harness />);
    const input = screen.getByRole('textbox', { name: 'Set tries, value' });
    await userEvent.clear(input);
    await userEvent.type(input, '1.5');
    await userEvent.tab();
    expect(screen.getByText('Use a whole number.')).toBeTruthy();
    expect((nodeOf('lost_card')?.['set'] as Record<string, unknown>)['timeout']).toEqual({ tries: 1 });
  });

  it('shows a server problem on its row in plain words', () => {
    render(<Harness issues={[{ code: 'when_duplicate', severity: 'error', message: 'two routes on timeout test the same condition', path: 'steps.lost_card.when.timeout.1' }]} />);
    const row = screen.getByRole('combobox', { name: 'Route 2, key' }).closest('li');
    expect(row?.className).toContain('is-error');
    expect(within(row ?? document.body).getByText(/never runs/)).toBeTruthy();
    expect(screen.queryByText('two routes on timeout test the same condition')).toBeNull();
  });
});
