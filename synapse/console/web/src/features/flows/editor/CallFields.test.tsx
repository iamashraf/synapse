import { useState } from 'react';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import type { FlowGraph, JsonValue } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { cardStateV1 } from '@/api/fixtures/stateFlows';
import { renderWithProviders } from '@/test/helpers';
import { CallFields } from './CallFields';
import type { PathIssue } from './issueText';
import { initEditor, reduce } from './state';

let latest: FlowGraph = cardStateV1;
function Harness({ issues = [] }: { readonly issues?: readonly PathIssue[] }) {
  const [state, setState] = useState(() => initEditor(cardStateV1, null, 'k'));
  const node = state.graph.nodes.find((n) => n.id === 'handover');
  if (!node) throw new Error('no step');
  const patch = (p: Readonly<Record<string, JsonValue>>) => { const next = reduce(state, { type: 'updateNode', id: 'handover', patch: p }); latest = next.graph; setState(next); };
  return <CallFields node={node} graph={state.graph} disabled={false} reasonId={undefined} issues={issues} onPatch={patch} />;
}

describe('call step fields', () => {
  beforeEach(() => { latest = cardStateV1; setFixtureUser('admin'); });

  it('picks the flow from published flows; a flow with no active version and this flow are disabled with the reason', async () => {
    const user = userEvent.setup();
    renderWithProviders(<Harness />);
    const select = await screen.findByRole('combobox', { name: /Flow to call/ });
    await user.click(select);
    const list = await screen.findByRole('listbox');
    await within(list).findByText('dispute_line, v1 active');
    expect(list.querySelector('[data-value="card_state"]')?.getAttribute('aria-disabled')).toBe('true');
    expect(within(list).getByText('card_state, this flow')).toBeTruthy();
    expect(list.querySelector('[data-value="main_line"]')?.getAttribute('aria-disabled')).toBe('true');
    expect(within(list).getByText('main_line, no active version')).toBeTruthy();
    await user.click(within(list).getByText('card-lost, v2 active'));
    expect(latest.nodes.find((n) => n.id === 'handover')?.['flow']).toBe('card-lost');
  });

  it('checks each carried key against the target: same type, different type, not declared there', async () => {
    renderWithProviders(<Harness />);
    expect(await screen.findByText('Same type in dispute_line: one of debit, credit')).toBeTruthy();
    expect(screen.getByText('Number here, Id in dispute_line. Carry only matching types.')).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: 'tries' }).getAttribute('aria-invalid')).toBe('true');
    expect(screen.getByText('Not declared in dispute_line, so it cannot be carried')).toBeTruthy();
    const blocked = screen.getByRole('checkbox', { name: 'asked_twice' });
    expect(blocked.getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(blocked);
    expect(latest.nodes.find((n) => n.id === 'handover')?.['carry']).toEqual(['card_kind', 'tries']);
    await userEvent.click(screen.getByRole('checkbox', { name: 'tries' }));
    expect(latest.nodes.find((n) => n.id === 'handover')?.['carry']).toEqual(['card_kind']);
  });

  it('shows the server cycle and depth errors at the flow field, in plain words with the chain', async () => {
    renderWithProviders(<Harness issues={[{ code: 'call_too_deep', severity: 'error', message: 'calls go 4 flows deep (card_state, dispute_line, a, b, c); at most 3 are allowed', path: 'steps.handover.flow' }]} />);
    const select = await screen.findByRole('combobox', { name: /Flow to call/ });
    expect(select.getAttribute('aria-invalid')).toBe('true');
    const said = document.getElementById(select.getAttribute('aria-describedby') ?? '');
    expect(said?.textContent).toBe('These calls go too deep: card_state, dispute_line, a, b, c. At most 3 are allowed.');
  });
});
