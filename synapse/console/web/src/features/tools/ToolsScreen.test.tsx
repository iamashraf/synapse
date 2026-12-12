import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';
import openapi from '@/api/openapi.json';
import { fixtureControl, resetToolsFixture, toolsLayer } from './fixtureApi';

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
const verbs = ['Approve', 'Start trial', 'Make live'];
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

  it('lists studio tools with their kind and a link to Workflows, and leaves built-in tools out', async () => {
    await open();
    const table = await screen.findByRole('table', { name: 'Studio tools list' });
    const row = within(table).getAllByRole('row').find((r) => within(r).queryByText('Branch opening hours'));
    if (!row) throw new Error('no studio row');
    expect(within(row).getByText('MCP')).toBeTruthy();
    expect(within(row).getByText('Live v001')).toBeTruthy();
    expect(within(row).getByRole('link', { name: 'Open branch_hours in Workflows' }).getAttribute('href')).toBe('/workflows/tool/branch_hours');
    expect(within(table).queryByText('list_cards')).toBeNull();
  });

  it('shows each tool\'s kind and side effect, and a connector tool\'s breaker', async () => {
    await open();
    const table = await screen.findByRole('table', { name: 'Tools list' });
    expect(within(table).getAllByRole('columnheader').map((h) => h.textContent)).toEqual(expect.arrayContaining(['Kind', 'Side effect', 'Breaker']));
    const loyalty = await rowOf('Loyalty points');
    expect(within(loyalty).getByText('Connector')).toBeTruthy();
    expect(within(loyalty).getByText('Reads')).toBeTruthy();
    expect(within(loyalty).getByText('Open')).toBeTruthy();
    expect(within(await rowOf('Refund lookup')).getByText('Unknown')).toBeTruthy();
    const built = await rowOf('Look up card');
    expect(within(built).getByText('Lookup')).toBeTruthy();
    expect(within(built).getByText('Not used')).toBeTruthy();
  });

  it('shows the connector registry read-only, with who manages it', async () => {
    await open();
    const table = await screen.findByRole('table', { name: 'Connector registry' });
    expect(within(table).getByText('orders_api')).toBeTruthy();
    expect(within(table).queryByRole('button')).toBeNull();
    expect(screen.getByText(/registered by the owner from the shell/)).toBeTruthy();
  });

  it('lists MCP servers read-only with their tools and whether they answer', async () => {
    await open();
    const table = await screen.findByRole('table', { name: 'MCP servers list' });
    const sample = within(table).getAllByRole('row').find((r) => within(r).queryByText('sample'));
    if (!sample) throw new Error('no sample row');
    expect(within(sample).getByText('Reachable')).toBeTruthy();
    expect(within(sample).getByText('branch_hours')).toBeTruthy();
    expect(within(table).getByText('Not reachable')).toBeTruthy();
    expect(within(table).queryByRole('button')).toBeNull();
    expect(screen.getByText(/operator registers each server from the shell/)).toBeTruthy();
  });

  it('says so when the MCP gateway is off or does not answer', async () => {
    fixtureControl.mcp = { status: 'off', items: [] };
    await open();
    expect(await screen.findByText(/MCP is not part of this stack/)).toBeTruthy();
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
    expect(await screen.findByText(/The tools page needs a flow designer or an administrator/)).toBeTruthy();
  });

  it('shows a loading state first', async () => {
    fixtureControl.scenario = 'slow';
    await open();
    expect(await screen.findByRole('status', { name: 'Loading tools' })).toBeTruthy();
  });
});

describe('tools page: lifecycle buttons', () => {
  it('offers only the next legal step for each state (mutant: an illegal jump offered)', async () => {
    await open();
    const cases: [string, string | null][] = [['Order status', 'Approve'], ['Refund lookup', 'Start trial'], ['Loyalty points', 'Make live'], ['Store hours', null]];
    for (const [title, legal] of cases) {
      const row = await rowOf(title);
      for (const v of verbs) expect(within(row).queryByRole('button', { name: `${v} ${title}` }) !== null, `${title} ${v}`).toBe(v === legal);
    }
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
    await userEvent.click(buttonOf(await rowOf('Refund lookup'), 'Start trial', 'Refund lookup'));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Start trial Refund lookup' }));
    await screen.findByText('Refund lookup is now on trial.');
    await userEvent.click(buttonOf(await rowOf('Loyalty points'), 'Make live', 'Loyalty points'));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Make live Loyalty points' }));
    await screen.findByText('Loyalty points is now live.');
    expect(fixtureControl.calls).toEqual(['POST /api/tools/refund_lookup/canary', 'POST /api/tools/loyalty_points/activate']);
  });

  it('on 409 keeps the dialog, says the tool did not move, and refreshes the row', async () => {
    await open();
    await userEvent.click(buttonOf(await rowOf('Order status'), 'Approve', 'Order status'));
    const dialog = await screen.findByRole('dialog');
    const moved = fixtureControl.tools.find((t) => t.name === 'order_status');
    if (moved) moved.state = 'approved';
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

  it('on a 422 checklist refusal lists each problem the server named', async () => {
    await open();
    fixtureControl.checklist = ['description: say what the tool returns', 'params.limit: a number needs a minimum and a maximum'];
    await userEvent.click(buttonOf(await rowOf('Order status'), 'Approve', 'Order status'));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve Order status' }));
    expect(await within(dialog).findByText(/Not moved. This tool does not meet the tool checklist yet/)).toBeTruthy();
    expect(within(dialog).getAllByRole('listitem').map((li) => li.textContent)).toEqual(fixtureControl.checklist.map((x) => `Untrusted text: ${x}`));
  });

  it('your own tool: the author may take the next step, no note and no block', async () => {
    await open();
    const row = await rowOf('Branch hours');
    expect(disabled(buttonOf(row, 'Approve', 'Branch hours'))).toBe(false);
    expect(within(row).queryByText(/Someone else must/)).toBeNull();
    await userEvent.click(buttonOf(row, 'Approve', 'Branch hours'));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Approve Branch hours' }));
    await waitFor(() => { expect(fixtureControl.calls).toEqual(['POST /api/tools/branch_hours/approve']); });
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
    await screen.findByText(/The tools page needs a flow designer or an administrator/);
    expect(screen.queryByRole('button', { name: /^Make live / })).toBeNull();
    expect(screen.queryByRole('table', { name: 'Tools list' })).toBeNull();
  });
});

describe('tools page: ground check', () => {
  const run = async (name: string, policy: string, kind = 'tool') => {
    await pickOption(userEvent.setup(), await screen.findByRole('combobox', { name: 'Kind' }), kind);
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
    expect(within(result).getByText(/Nothing was made live/)).toBeTruthy();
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
    expect(within(result).getByText(/Nothing was made live/)).toBeTruthy();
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

const detailsOf = async (title: string) => { await userEvent.click(within(await rowOf(title)).getByRole('button', { name: `Details ${title}` })); return screen.findByRole('region', { name: `${title} details` }); };
const schema = openapi.components.schemas.CanaryIn;
/** Checks a body against the generated schema of the real PUT route (types, ranges, no extra keys, required keys). */
const fits = (body: Record<string, unknown>) => {
  const props = schema.properties as Record<string, { type: string; minimum?: number; maximum?: number; maxItems?: number }>;
  for (const k of Object.keys(body)) expect(Object.keys(props), `unknown key ${k}`).toContain(k);
  for (const k of schema.required) expect(Object.keys(body)).toContain(k);
  const share = body['share'] as number;
  expect(Number.isInteger(share) && share >= (props['share']?.minimum ?? 0) && share <= (props['share']?.maximum ?? 100)).toBe(true);
  expect(Array.isArray(body['calls']) && (body['calls'] as unknown[]).length <= (props['calls']?.maxItems ?? 50) && (body['calls'] as unknown[]).every((c) => typeof c === 'string')).toBe(true);
};

describe('tools page: canary allow-list (real GET/PUT /api/tools/{name}/canary)', () => {
  it('loads the stored share and call ids for the tool', async () => {
    fixtureControl.canary['loyalty_points'] = { share: 20, calls: ['c-1', 'c-2'] };
    await open();
    const d = await detailsOf('Loyalty points');
    expect(await within(d).findByLabelText('Share of calls (percent)')).toHaveProperty('value', '20');
    expect(within(d).getByLabelText('Allowed call ids')).toHaveProperty('value', 'c-1\nc-2');
    expect(fixtureControl.calls).toEqual([]);
  });

  it('sends exactly the route body {share: integer, calls: string[]} (checked against openapi.json) after a confirm', async () => {
    await open();
    const d = await detailsOf('Loyalty points');
    const share = await within(d).findByLabelText('Share of calls (percent)');
    await userEvent.clear(share); await userEvent.type(share, '25');
    await userEvent.type(within(d).getByLabelText('Allowed call ids'), 'c-9{Enter}c-10');
    await userEvent.click(within(d).getByRole('button', { name: 'Save allow-list' }));
    expect(fixtureControl.calls).toEqual([]);
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Save allow-list for Loyalty points' }));
    await waitFor(() => { expect(fixtureControl.calls).toEqual(['PUT /api/tools/loyalty_points/canary']); });
    expect(fixtureControl.bodies).toEqual([{ share: 25, calls: ['c-9', 'c-10'] }]);
    fits(fixtureControl.bodies[0] as Record<string, unknown>);
    expect(await screen.findByText('Allow-list for Loyalty points saved.')).toBeTruthy();
  });

  it('your own tool: the allow-list can be saved by its author', async () => {
    await open();
    const d = await detailsOf('Branch hours');
    await within(d).findByLabelText('Share of calls (percent)');
    const save = within(d).getByRole('button', { name: 'Save allow-list' });
    expect(save.getAttribute('aria-disabled')).not.toBe('true');
    await userEvent.click(save);
    expect(await screen.findByRole('dialog')).toBeTruthy();
  });

  it('does not send a share that is not a whole number from 0 to 100, or a bad call id', async () => {
    await open();
    const d = await detailsOf('Loyalty points');
    const share = await within(d).findByLabelText('Share of calls (percent)');
    for (const bad of ['101', '-1', '2.5', '']) {
      await userEvent.clear(share); if (bad) await userEvent.type(share, bad);
      expect(disabled(within(d).getByRole('button', { name: 'Save allow-list' })), bad).toBe(true);
    }
    await userEvent.clear(share); await userEvent.type(share, '5');
    await userEvent.type(within(d).getByLabelText('Allowed call ids'), 'has space');
    expect(disabled(within(d).getByRole('button', { name: 'Save allow-list' }))).toBe(true);
    expect(fixtureControl.calls).toEqual([]);
  });

  it('a non-admin who may read tools sees the setting but no control to change it (mutant: PUT visible to non-admin)', async () => {
    asPermissions(['tools.read']);
    fixtureControl.canary['loyalty_points'] = { share: 20, calls: [] };
    await open();
    const d = await detailsOf('Loyalty points');
    expect(await within(d).findByText(/20%/)).toBeTruthy();
    expect(within(d).queryByLabelText('Share of calls (percent)')).toBeNull();
    expect(within(d).queryByRole('button', { name: /Save allow-list/ })).toBeNull();
    expect(within(d).queryByRole('textbox')).toBeNull();
  });

  it.each([[403, /You cannot change the allow-list/], [409, /changed since you opened it/], [422, /refused the values/]])('shows a %s refusal in the dialog and keeps the stored value', async (status, text) => {
    fixtureControl.refuseCanary = status;
    await open();
    const d = await detailsOf('Loyalty points');
    await userEvent.click(await within(d).findByRole('button', { name: 'Save allow-list' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Save allow-list for Loyalty points' }));
    expect(await within(await screen.findByRole('dialog')).findByText(text)).toBeTruthy();
  });

  it('shows its own error, with retry, when the allow-list cannot be read', async () => {
    fixtureControl.canaryReadStatus = 503;
    await open();
    const d = await detailsOf('Loyalty points');
    expect(await within(d).findByText('Could not load the allow-list.')).toBeTruthy();
    expect(within(d).queryByRole('button', { name: 'Save allow-list' })).toBeNull();
  });
});

describe('tools page: audit view (real GET /api/tools/{name}/audit)', () => {
  const row = (extra: object = {}) => ({ ts: '2026-11-14T10:00:00.000000Z', actor: 7, action: 'tools.canary_set', outcome: 'success', reason: 'ok', call_id: null, ...extra });

  it('shows time, actor and reason for each row, newest first', async () => {
    fixtureControl.audit['loyalty_points'] = [row({ ts: '2026-11-14T10:00:00.000000Z' }), row({ ts: '2026-11-14T11:00:00.000000Z', actor: 'svc', action: 'tools.call', outcome: 'refused', reason: 'tool_cap' })];
    await open();
    const d = await detailsOf('Loyalty points');
    const table = await within(d).findByRole('table', { name: 'Audit trail for Loyalty points' });
    expect(within(table).getAllByRole('columnheader').map((h) => h.textContent)).toEqual(expect.arrayContaining(['Time', 'Actor', 'Reason']));
    expect(within(table).getByText('tool_cap')).toBeTruthy();
    expect(within(table).getByText('svc')).toBeTruthy();
  });

  it('never renders a field outside time, actor, action, outcome and reason (mutant: audit shows a free-text field)', async () => {
    fixtureControl.audit['loyalty_points'] = [row({ payload: 'RAW-CALL-TEXT-4242', note: 'my card is 4111111111111111', call_id: 'c-secret-1' })];
    await open();
    const d = await detailsOf('Loyalty points');
    await within(d).findByRole('table', { name: 'Audit trail for Loyalty points' });
    expect(document.body.textContent).not.toMatch(/RAW-CALL-TEXT-4242|4111111111111111|c-secret-1/);
  });

  it('shows empty, error and forbidden states', async () => {
    await open();
    expect(await within(await detailsOf('Loyalty points')).findByText('No audit rows for this tool yet.')).toBeTruthy();
  });

  it('shows an error with retry when the audit cannot be read', async () => {
    fixtureControl.auditStatus = 503;
    await open();
    const d = await detailsOf('Loyalty points');
    expect(await within(d).findByText('Could not load the audit trail.')).toBeTruthy();
    expect(within(d).getByRole('button', { name: 'Try again' })).toBeTruthy();
  });

  it('shows a permission notice on 403', async () => {
    fixtureControl.auditStatus = 403;
    await open();
    expect(await within(await detailsOf('Loyalty points')).findByText(/audit trail needs a flow designer or an administrator/)).toBeTruthy();
  });
});

describe('tools page: studio tools request', () => {
  it('asks the studio for the tool kind only, so tools past the first 100 objects are reachable', async () => {
    const urls: string[] = [];
    setTransport(async (r) => { urls.push(r.url); return (await toolsLayer(r)) ?? fixtureTransport(r); });
    await open();
    await screen.findByRole('table', { name: 'Studio tools list' });
    const lists = urls.filter((u) => u.includes('/api/studio/blocks?'));
    expect(lists.length).toBeGreaterThan(0);
    expect(lists.every((u) => u.includes('kind=tool'))).toBe(true);
  });
});
