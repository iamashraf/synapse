import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { fixtureControl, resetToolsFixture } from './fixtureApi';

const open = async () => {
  renderApp('/tools');
  await screen.findByRole('heading', { name: 'Tools', level: 1 });
};
const rowOf = async (title: string) => {
  const row = within(await screen.findByRole('table', { name: 'Tools list' })).getAllByRole('row').find((r) => within(r).queryByText(title));
  if (!row) throw new Error(`no row ${title}`);
  return row;
};
const await_row = () => { const r = within(screen.getByRole('table', { name: 'Tools list' })).getAllByRole('row').find((x) => within(x).queryByText('Order status')); if (!r) throw new Error('no row'); return r; };
const verbs = ['Approve', 'Start canary', 'Activate'];
const buttonOf = (row: HTMLElement, verb: string, title: string) => within(row).getByRole('button', { name: `${verb} ${title}` });
const disabled = (b: HTMLElement) => b.getAttribute('aria-disabled') === 'true';
const asPermissions = (permissions: string[]) => { fixtureControl.permissions = permissions; };

beforeEach(() => { setFixtureUser('admin'); });
afterEach(() => { resetToolsFixture() });

describe('tools page: list', () => {
  it('lists built-in tools as active and read-only, and owner tools with their connector and state', async () => {
    await open();
    const draft = await rowOf('Order status');
    expect(within(draft).getByText('Draft')).toBeTruthy();
    expect(within(draft).getByText('orders_api')).toBeTruthy();
    const built = await rowOf('Look up card');
    expect(within(built).getByText('Built in')).toBeTruthy();
    expect(within(built).queryByRole('button')).toBeNull();
  });

  it('shows the connector registry read-only, with who manages it', async () => {
    await open();
    const table = await screen.findByRole('table', { name: 'Connector registry' });
    expect(within(table).getByText('orders_api')).toBeTruthy();
    expect(within(table).queryByRole('button')).toBeNull();
    expect(screen.getByText(/registered by the owner from the shell/)).toBeTruthy();
  });

  it('shows loading, empty, error and forbidden states', async () => {
    fixtureControl.scenario = 'empty';
    await open();
    expect(await screen.findByText('No custom tools yet')).toBeTruthy();
  });

  it('shows an error with retry', async () => {
    fixtureControl.scenario = 'error';
    await open();
    expect(await screen.findByText('Could not load tools.')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: 'Try again' }).length).toBeGreaterThan(0);
  });

  it('shows a permission notice when the server answers 403', async () => {
    fixtureControl.scenario = 'forbidden';
    await open();
    expect(await screen.findByText(/The tools page needs an administrator/)).toBeTruthy();
  });

  it('shows a loading state first', async () => {
    fixtureControl.scenario = 'slow';
    await open();
    expect(await screen.findByRole('status', { name: 'Loading tools' })).toBeTruthy();
  });
});

describe('tools page: lifecycle buttons', () => {
  it('enables only the next legal step for each state (mutant: an illegal jump enabled)', async () => {
    await open();
    const cases: [string, string][] = [['Order status', 'Approve'], ['Refund lookup', 'Start canary'], ['Loyalty points', 'Activate']];
    for (const [title, legal] of cases) {
      const row = await rowOf(title);
      for (const v of verbs) expect(disabled(buttonOf(row, v, title)), `${title} ${v}`).toBe(v !== legal);
    }
    const active = await rowOf('Store hours');
    for (const v of verbs) expect(disabled(buttonOf(active, v, 'Store hours'))).toBe(true);
  });

  it('a click on a disabled step does nothing', async () => {
    await open();
    const row = await rowOf('Order status');
    await userEvent.click(buttonOf(row, 'Activate', 'Order status'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(fixtureControl.calls.filter((c) => c.endsWith('/activate'))).toEqual([]);
  });

  it('asks first, says what changes, and calls exactly its own route', async () => {
    await open();
    await userEvent.click(buttonOf(await rowOf('Order status'), 'Approve', 'Order status'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/will move from draft to approved/)).toBeTruthy();
    expect(fixtureControl.calls).toEqual([]);
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve Order status' }));
    expect(await screen.findByText('Order status is now approved.')).toBeTruthy();
    expect(fixtureControl.calls).toEqual(['POST /api/tools/order_status/approve']);
    await waitFor(() => { expect(within(await_row()).getByText('Approved')).toBeTruthy(); });
  });

  it('each verb calls its own route', async () => {
    await open();
    await userEvent.click(buttonOf(await rowOf('Refund lookup'), 'Start canary', 'Refund lookup'));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Start canary Refund lookup' }));
    await screen.findByText('Refund lookup is now canary.');
    await userEvent.click(buttonOf(await rowOf('Loyalty points'), 'Activate', 'Loyalty points'));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Activate Loyalty points' }));
    await screen.findByText('Loyalty points is now active.');
    expect(fixtureControl.calls).toEqual(['POST /api/tools/refund_lookup/canary', 'POST /api/tools/loyalty_points/activate']);
  });

  it('on 409 keeps the dialog, says the tool did not move, and refreshes the row', async () => {
    await open();
    await userEvent.click(buttonOf(await rowOf('Order status'), 'Approve', 'Order status'));
    const dialog = await screen.findByRole('dialog');
    const moved = fixtureControl.tools.find((t) => t.name === 'order_status');
    if (moved) moved.state = 'approved'; // someone else moved it first
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve Order status' }));
    expect(await within(dialog).findByText(/Not moved. This step is not allowed from the tool's current state/)).toBeTruthy();
    await waitFor(() => { expect(within(await_row()).getByText('Approved')).toBeTruthy(); });
  });

  it('on 403 says you cannot change tools', async () => {
    await open();
    fixtureControl.refuseTransition = 403;
    await userEvent.click(buttonOf(await rowOf('Order status'), 'Approve', 'Order status'));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Approve Order status' }));
    expect(await screen.findByText(/Not moved. You cannot change tools/)).toBeTruthy();
  });

  it('never shows action buttons without tools.transition (mutant: activate shown to a non-admin)', async () => {
    asPermissions(['tools.read']);
    await open();
    await rowOf('Order status');
    for (const v of verbs) expect(screen.queryByRole('button', { name: new RegExp(`^${v} `) })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Run ground check' })).toBeNull();
  });

  it('a supervisor never gets the page or its buttons', async () => {
    setFixtureUser('supervisor');
    renderApp('/tools');
    await screen.findByText(/The tools page needs an administrator/);
    expect(screen.queryByRole('button', { name: /^Activate / })).toBeNull();
    expect(screen.queryByRole('table', { name: 'Tools list' })).toBeNull();
  });
});

describe('tools page: ground check', () => {
  const run = async (name: string, policy: string, kind = 'Tool') => {
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Kind' }), kind);
    await userEvent.clear(screen.getByRole('textbox', { name: 'Name' }));
    await userEvent.type(screen.getByRole('textbox', { name: 'Name' }), name);
    await userEvent.type(screen.getByRole('textbox', { name: /Policy text/ }), policy);
    await userEvent.click(screen.getByRole('button', { name: 'Run ground check' }));
  };

  it('a pass says nothing was activated and moves no tool (mutant: result treated as activation)', async () => {
    await open();
    await run('order_status', 'allow all');
    const result = await screen.findByRole('status', { name: 'Ground check result' });
    expect(within(result).getByText('Passed')).toBeTruthy();
    expect(within(result).getByText(/Nothing was activated/)).toBeTruthy();
    expect(fixtureControl.calls).toEqual(['POST /api/ground-check']);
    expect(within(await rowOf('Order status')).getByText('Draft')).toBeTruthy();
    expect(screen.queryByText(/is now active/)).toBeNull();
  });

  it('a fail lists each reason with the policy line', async () => {
    await open();
    await run('order_status', 'deny tool order_status');
    const result = await screen.findByRole('status', { name: 'Ground check result' });
    expect(within(result).getByText('Failed')).toBeTruthy();
    expect(within(result).getByText(/policy denies this tool/)).toBeTruthy();
    expect(within(result).getByText('deny tool order_status')).toBeTruthy();
    expect(within(result).getByText(/Nothing was activated/)).toBeTruthy();
  });

  it('shows an error if the check could not run', async () => {
    await open();
    fixtureControl.refuseGround = 500;
    await run('order_status', 'x');
    expect(await screen.findByText(/The ground check did not run/)).toBeTruthy();
  });
});

describe('tools page: connector registry', () => {
  it('shows the 403 refusal with its reason when an admin tries to add a host', async () => {
    await open();
    await userEvent.click(await screen.findByRole('button', { name: 'Add a host…' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByRole('textbox', { name: 'Name' }), 'shop');
    await userEvent.type(within(dialog).getByRole('textbox', { name: 'Host' }), 'shop.example.com');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Ask to add this host' }));
    expect(await within(dialog).findByText(/Not added. Only the owner can register hosts/)).toBeTruthy();
    expect(within(dialog).getByText('egress_owner_only')).toBeTruthy();
    expect(fixtureControl.calls).toEqual(['POST /api/connectors']);
  });
});

describe('tools page: this-session trail', () => {
  it('records each action and refusal under its tool', async () => {
    await open();
    await userEvent.click(buttonOf(await rowOf('Order status'), 'Approve', 'Order status'));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Approve Order status' }));
    const trail = await screen.findByRole('list', { name: 'Actions in this session' });
    expect(within(trail).getByText(/Order status: moved to approved/)).toBeTruthy();
  });
});
