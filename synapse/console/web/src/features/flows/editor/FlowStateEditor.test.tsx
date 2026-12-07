import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

const open = async (path: string, user: 'admin' | 'supervisor' = 'admin') => {
  setFixtureUser(user);
  renderApp(path);
  await screen.findByRole('group', { name: 'Flow canvas' });
};
const stateButton = () => screen.getByRole('button', { name: /^State/ });

/** The validate route answers with these issues; everything else is the fixture API. */
const answerWith = (issues: readonly Record<string, string>[]) => {
  setTransport(async (req) => (req.url.endsWith('/api/flows/validate')
    ? new Response(JSON.stringify({ ok: false, issues: issues.map((i) => ({ severity: 'error', ...i })), coverage: { edges: 0, covered: 0 }, picture: 'graph TD\n  __start__ --> freeze_confirm__enter' }), { status: 200, headers: { 'content-type': 'application/json' } })
    : fixtureTransport(req)));
};

describe('flow state in the editor', () => {
  it('a typed flow shows the graph-engine badge and State 3/16; the button and Alt+S open and close the section', async () => {
    await open('/flows/card_state?version=v001');
    expect(screen.getByText('Needs the graph engine')).toBeTruthy();
    expect(stateButton().textContent).toContain('3/16');
    expect(stateButton().getAttribute('aria-keyshortcuts')).toBe('Alt+S');
    await userEvent.click(stateButton());
    expect(stateButton().getAttribute('aria-pressed')).toBe('true');
    const section = screen.getByRole('region', { name: 'Flow state' });
    expect(within(section).getByText('3 of 16 keys')).toBeTruthy();
    fireEvent.keyDown(window, { key: 'ß', code: 'KeyS', altKey: true });
    expect(screen.queryByRole('region', { name: 'Flow state' })).toBeNull();
    fireEvent.keyDown(window, { key: 'ß', code: 'KeyS', altKey: true });
    expect(screen.getByRole('region', { name: 'Flow state' })).toBeTruthy();
  });

  it('a plain flow has no badge; declaring a key and deleting it leaves nothing unsaved (schema 1 again)', async () => {
    await open('/flows/card-lost?version=v003');
    expect(screen.queryByText('Needs the graph engine')).toBeNull();
    await userEvent.click(stateButton());
    await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
    await userEvent.type(screen.getByLabelText('Name'), 'asked');
    await userEvent.click(within(screen.getByRole('form', { name: 'New key' })).getByRole('button', { name: 'Add key' }));
    expect(screen.getByText('Needs the graph engine')).toBeTruthy();
    expect(screen.getByText('Unsaved changes')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: /asked/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Delete key…' }));
    expect(screen.queryByText('Needs the graph engine')).toBeNull();
    expect(screen.getByText('0 of 16 keys')).toBeTruthy();
    expect(screen.queryByText('Unsaved changes')).toBeNull();
  });

  it('the first key says the flow will need the graph engine, once', async () => {
    await open('/flows/card-lost?version=v003');
    const notice = () => screen.queryByText('This flow will need the graph engine.');
    const declare = async (name: string) => {
      await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
      await userEvent.type(screen.getByLabelText('Name'), name);
      await userEvent.click(within(screen.getByRole('form', { name: 'New key' })).getByRole('button', { name: 'Add key' }));
    };
    await userEvent.click(stateButton());
    expect(notice()).toBeNull();
    await declare('asked');
    expect(notice()).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Got it' }));
    expect(notice()).toBeNull();
    await declare('again');
    expect(notice()).toBeNull();
  });

  it('Undo on the first-key notice takes the key back; a flow that already has state shows none', async () => {
    await open('/flows/card-lost?version=v003');
    await userEvent.click(stateButton());
    await userEvent.click(screen.getByRole('button', { name: 'Add key' }));
    await userEvent.type(screen.getByLabelText('Name'), 'asked');
    await userEvent.click(within(screen.getByRole('form', { name: 'New key' })).getByRole('button', { name: 'Add key' }));
    await userEvent.click(within(screen.getByText('This flow will need the graph engine.').closest<HTMLElement>('[role="status"]') ?? document.body).getByRole('button', { name: 'Undo' }));
    expect(screen.queryByText('This flow will need the graph engine.')).toBeNull();
    expect(screen.getByText('0 of 16 keys')).toBeTruthy();
  });

  it('the state section is read only on a version that cannot be edited', async () => {
    await open('/flows/card_state?version=v001', 'supervisor');
    await userEvent.click(stateButton());
    expect(within(screen.getByRole('region', { name: 'Flow state' })).queryByRole('button', { name: 'Add key' })).toBeNull();
  });

  it('Problems speaks plain words with the field as words, and Go to field reaches the exact control for every path', async () => {
    answerWith([
      { code: 'state_default_wrong', message: 'the default of card_kind must be one of debit, credit', path: 'state.card_kind.default' },
      { code: 'state_value_wrong', step: 'lost_card', message: 'card_kind must be one of debit, credit', path: 'steps.lost_card.when.timeout.1.eq' },
      { code: 'state_value_wrong', step: 'lost_card', message: 'tries must be a int', path: 'steps.lost_card.set.timeout.tries' },
      { code: 'call_carry_wrong', step: 'handover', message: 'dispute_line must declare tries as a int to receive it', path: 'steps.handover.carry.1' },
      { code: 'call_cycle', step: 'handover', message: 'calls go round in a circle: card_state, dispute_line, card_state', path: 'steps.handover.flow' },
    ]);
    await open('/flows/card_state?version=v001');
    await userEvent.click(await screen.findByRole('button', { name: /5 problems/ }));
    const list = screen.getByRole('list', { name: 'Problems' });
    expect(within(list).getByText('These calls form a circle: card_state, dispute_line, card_state.')).toBeTruthy();
    expect(within(list).getByText('lost_card, Connections, timeout, Route 2, Value')).toBeTruthy();
    expect(within(list).queryByText('tries must be a int')).toBeNull();
    const go = async (n: number) => { await userEvent.click(within(screen.getByRole('list', { name: 'Problems' })).getAllByRole('button', { name: 'Go to field' })[n] ?? document.body); await new Promise((done) => { window.setTimeout(done, 10); }); };

    await go(0);
    expect(document.activeElement?.closest('[data-path]')?.getAttribute('data-path')).toBe('state.card_kind.default');
    await go(1);
    expect(document.activeElement?.getAttribute('aria-label')).toBe('Route 2, value');
    await go(2);
    expect(document.activeElement?.getAttribute('aria-label')).toBe('Set tries, value');
    await go(3);
    expect(document.activeElement?.closest('[data-path]')?.getAttribute('data-path')).toBe('steps.handover.carry.1');
    expect((document.activeElement as HTMLInputElement | null)?.type).toBe('checkbox');
    await go(4);
    expect(document.activeElement?.closest('[data-path]')?.getAttribute('data-path')).toBe('steps.handover.flow');
    expect(document.activeElement?.getAttribute('role')).toBe('combobox');
  });

  it('a refused publish of a graph-only flow shows the gate message word for word', async () => {
    await open('/flows/card_state?version=v001');
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v1' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Publish v1' }));
    await waitFor(() => { expect(screen.getByText('Not published.')).toBeTruthy(); });
    expect(screen.getByText('The gate refused this version: this flow uses typed state, set, when or a call step. Only the graph engine can run these, and it is off: FLOW_EXEC is not set to graph.')).toBeTruthy();
  });
});
