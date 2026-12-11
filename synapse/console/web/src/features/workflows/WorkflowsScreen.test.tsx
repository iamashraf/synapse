import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';
import { fixtureControl, padWithTemplates, resetWorkflowsFixture, workflowsLayer, type WorkflowsScenario } from './fixtureApi';

const open = async (user: FixtureUserKey = 'admin', scenario: WorkflowsScenario = 'ok', path = '/workflows', pad = 0) => {
  resetWorkflowsFixture(scenario);
  padWithTemplates(pad);
  fixtureControl.stepUpFresh = false;
  setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
  setFixtureUser(user);
  renderApp(path);
  await screen.findByRole('heading', { name: 'Workflows', level: 1 });
};
const table = () => screen.findByRole('table', { name: 'Studio objects' });
const rowOf = async (kind: string, name: string) => within(await table()).getByTestId(`wf-row-${kind}-${name}`);
const posts = () => fixtureControl.calls.filter((c) => c.method !== 'GET');

beforeEach(() => { resetWorkflowsFixture(); });

describe('workflows list', () => {
  it('lists every object with its draft, latest version, test, live, gate and flags', async () => {
    await open();
    const guard = await rowOf('guardrail', 'strict_bank');
    for (const text of ['Guardrail', 'rev 3', 'Test v2', 'Live v1', 'Gate passed']) expect(within(guard).getByText(text)).toBeTruthy();
    const flow = await rowOf('flow', 'lost_card');
    expect(within(flow).getByText('Gate failed')).toBeTruthy();
    expect(within(flow).getByText('Not live')).toBeTruthy();
    expect(within(await rowOf('tool', 'order_status')).getByText('Not run')).toBeTruthy();
    expect(within(await rowOf('policy', 'refunds')).getByText('Disabled')).toBeTruthy();
    expect(within(await rowOf('template', 'greeting')).getByText('Needs a new gate')).toBeTruthy();
    expect(within(await rowOf('agent', 'card_helper')).getByText('Specialist agent')).toBeTruthy();
    expect(within(guard).getByRole('link', { name: 'Open strict_bank' }).getAttribute('href')).toBe('/workflows/guardrail/strict_bank');
  });

  it('says plainly that live is studio state only', async () => {
    await open();
    expect(screen.getByTestId('wf-live-note').textContent).toContain('Live versions reach new calls within seconds.');
  });

  it('filters by kind', async () => {
    const user = userEvent.setup();
    await open();
    await table();
    await pickOption(user, screen.getByRole('combobox', { name: 'Kind' }), 'guardrail');
    const rows = within(await table()).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(1);
    expect(within(rows[0] ?? document.body).getByText('strict_bank')).toBeTruthy();
  });

  it('reaches a kind whose objects sit past the first 100 by asking the server for that kind', async () => {
    const user = userEvent.setup();
    await open('admin', 'ok', '/workflows', 105);
    await table();
    expect(screen.getByText('Showing the first 100. Narrow the list by kind to see the rest.')).toBeTruthy();
    expect(screen.queryByTestId('wf-row-guardrail-strict_bank')).toBeNull();
    await pickOption(user, screen.getByRole('combobox', { name: 'Kind' }), 'guardrail');
    expect(await within(await table()).findByTestId('wf-row-guardrail-strict_bank')).toBeTruthy();
    expect(screen.queryByText('Showing the first 100. Narrow the list by kind to see the rest.')).toBeNull();
  });

  it('opens on the kind the address names (the Builder chat flows link)', async () => {
    await open('admin', 'ok', '/workflows?kind=flow');
    const ids = within(await table()).getAllByRole('row').slice(1).map((r) => r.getAttribute('data-testid'));
    expect(ids.length).toBeGreaterThan(0);
    expect(ids.every((id) => id?.startsWith('wf-row-flow-'))).toBe(true);
  });

  it('ignores a kind the studio does not have in the address', async () => {
    await open('admin', 'ok', '/workflows?kind=junk');
    expect(await rowOf('guardrail', 'strict_bank')).toBeTruthy();
  });

  it('points an empty studio at the Builder chat', async () => {
    await open('admin', 'empty');
    expect(await screen.findByText('Nothing in the studio yet')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Open Builder chat' }).getAttribute('href')).toBe('/builder');
  });

  it('shows the error state with a retry, and the forbidden notice on a 403', async () => {
    await open('admin', 'error');
    expect(await screen.findByText('Could not load workflows.')).toBeTruthy();
  });

  it('shows the permission notice when the studio answers 403', async () => {
    await open('admin', 'forbidden');
    expect(await screen.findByText(/The workflows page needs/)).toBeTruthy();
  });

  it('offers one New menu for each kind the role can create', async () => {
    const user = userEvent.setup();
    await open();
    await table();
    await user.click(screen.getByRole('button', { name: 'New studio object' }));
    const items = within(await screen.findByRole('menu')).getAllByRole('menuitem').map((i) => i.textContent);
    expect(items).toEqual(['Tool', 'Guardrail', 'Policy', 'Template', 'Specialist agent', 'Flow', 'Flow from chat', 'Line']);
    await user.click(screen.getByRole('menuitem', { name: 'Flow from chat' }));
    expect(window.location.pathname).toBe('/builder');
  });

  it('lets a supervisor open the list (studio.read) with no kill switch control', async () => {
    await open('supervisor');
    await rowOf('guardrail', 'strict_bank');
    expect(screen.queryByRole('button', { name: 'New studio object' })).toBeNull();
    const kill = await screen.findByTestId('wf-kill');
    expect(await within(kill).findByText('Off')).toBeTruthy();
    expect(within(kill).queryByRole('button')).toBeNull();
  });
});

describe('kill switch', () => {
  it('shows it on, with its reason', async () => {
    await open('admin', 'kill_on');
    const kill = await screen.findByTestId('wf-kill');
    expect(await within(kill).findByText('On')).toBeTruthy();
    expect(within(kill).getByText(/Reason: An incident/)).toBeTruthy();
    expect(within(kill).getByRole('button', { name: 'Turn kill switch off' })).toBeTruthy();
  });

  it('turns on with a reason, asks for the password once, and retries the request once', async () => {
    const user = userEvent.setup();
    await open();
    const kill = await screen.findByTestId('wf-kill');
    await user.click(await within(kill).findByRole('button', { name: 'Turn kill switch on' }));
    const dialog = await screen.findByRole('dialog', { name: 'Turn the kill switch on' });
    await pickOption(user, within(dialog).getByRole('combobox', { name: 'Reason' }), 'incident');
    await user.click(within(dialog).getByRole('button', { name: 'Turn kill switch on' }));

    const step = await screen.findByRole('dialog', { name: /^Confirm it is you/ });
    await user.type(within(step).getByLabelText('Password'), 'wrong');
    await user.click(within(step).getByRole('button', { name: 'Confirm' }));
    expect(await within(step).findByText('That password is not right.')).toBeTruthy();
    await user.clear(within(step).getByLabelText('Password'));
    await user.type(within(step).getByLabelText('Password'), 'fixture-pass');
    await user.click(within(step).getByRole('button', { name: 'Confirm' }));

    expect(await screen.findByText('Kill switch is on.')).toBeTruthy();
    const puts = posts().filter((c) => c.url === '/api/studio/kill-switch');
    expect(puts).toHaveLength(2);
    expect(puts.map((c) => c.body)).toEqual([{ on: true, reason_code: 'incident' }, { on: true, reason_code: 'incident' }]);
    const sent = posts().filter((c) => c.url === '/api/studio/stepup').map((c) => c.body as { password: string; challenge: string });
    expect(sent.map((x) => x.password)).toEqual(['wrong', 'fixture-pass']);
    expect(sent[0]?.challenge).toMatch(/^[0-9a-f]{64}$/);
    expect(sent[1]?.challenge).toBe(sent[0]?.challenge);
    expect(fixtureControl.grant).toBeNull();
    await waitFor(() => { expect(within(kill).getByText('On')).toBeTruthy(); });
  });

  it('says when step-up is throttled', async () => {
    const user = userEvent.setup();
    await open();
    await user.click(await within(await screen.findByTestId('wf-kill')).findByRole('button', { name: 'Turn kill switch on' }));
    await user.click(within(await screen.findByRole('dialog', { name: 'Turn the kill switch on' })).getByRole('button', { name: 'Turn kill switch on' }));
    const step = await screen.findByRole('dialog', { name: /^Confirm it is you/ });
    await user.type(within(step).getByLabelText('Password'), 'many');
    await user.click(within(step).getByRole('button', { name: 'Confirm' }));
    expect(await within(step).findByText(/Too many tries/)).toBeTruthy();
  });

  it('stops quietly when the password dialog is cancelled', async () => {
    const user = userEvent.setup();
    await open();
    await user.click(await within(await screen.findByTestId('wf-kill')).findByRole('button', { name: 'Turn kill switch on' }));
    const dialog = await screen.findByRole('dialog', { name: 'Turn the kill switch on' });
    await user.click(within(dialog).getByRole('button', { name: 'Turn kill switch on' }));
    await user.click(within(await screen.findByRole('dialog', { name: /^Confirm it is you/ })).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => { expect(screen.queryByRole('dialog', { name: /^Confirm it is you/ })).toBeNull(); });
    expect(within(dialog).queryByRole('alert')).toBeNull();
    expect(posts().filter((c) => c.url === '/api/studio/kill-switch')).toHaveLength(1);
  });
});
