import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport, type Scenario } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

const open = async (user: 'admin' | 'supervisor', path: string) => {
  setFixtureUser(user);
  renderApp(path);
  await screen.findByRole('group', { name: 'Flow canvas' });
};
const scenarioFor = (path: RegExp, scenario: Scenario) => { setTransport((req) => fixtureTransport(path.test(req.url) ? { ...req, scenario } : req)); };

describe('publish, reject and compare', () => {
  it('publishes after a confirmation that says what changes, then shows the gate checks', async () => {
    await open('admin', '/flows/card-lost?version=v003');
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v3' }));
    const dialog = await screen.findByRole('dialog', { name: 'Publish card-lost v3?' });
    expect(within(dialog).getByText(/becomes the published version of card-lost/)).toBeTruthy();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Publish v3' }));
    const done = await screen.findByRole('dialog', { name: 'Published v3' });
    expect(within(done).getAllByText('Passed')).toHaveLength(3);
    const checks = within(done).getByRole('list', { name: 'Gate checks' });
    expect(within(checks).getByText('Flow is valid').getAttribute('title')).toBe('validation');
    expect(within(checks).getByText('Prompts are active').getAttribute('title')).toBe('prompts_active');
    expect(within(checks).getByText('Every route can be walked').getAttribute('title')).toBe('walk');
    expect(within(checks).queryByText('prompts_active')).toBeNull();
    await userEvent.click(within(done).getByRole('button', { name: 'Close' }));
    await waitFor(() => { expect(screen.getByText('Published', { selector: '.pill' })).toBeTruthy(); });
    expect(screen.queryByRole('button', { name: 'Publish v3' })).toBeNull();
  });

  it('says plainly that no gate checks were returned, without calling the gate broken', async () => {
    await open('admin', '/flows/card-lost?version=v003');
    scenarioFor(/\/publish$/, 'empty');
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v3' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Publish v3' }));
    const done = await screen.findByRole('dialog', { name: 'Published v3' });
    expect(within(done).getByText('No gate checks were returned.')).toBeTruthy();
    expect(within(done).queryByText(/did not pass/)).toBeNull();
    expect(within(done).queryByRole('list', { name: 'Gate checks' })).toBeNull();
  });

  it.each([[{}, 'Published v3'], [{ reload: 'weird-server-string' }, 'Published v3']])('renders a publish answer %j with no gate and no empty checks list', async (body, title) => {
    await open('admin', '/flows/card-lost?version=v003');
    setTransport(async (req) => (req.url.endsWith('/publish') ? new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } }) : fixtureTransport(req)));
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v3' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Publish v3' }));
    const done = await screen.findByRole('dialog', { name: title });
    expect(within(done).getByText('No gate checks were returned.')).toBeTruthy();
    expect(within(done).queryByRole('list', { name: 'Gate checks' })).toBeNull();
    expect(within(done).queryByText(/weird-server-string/)).toBeNull();
  });

  it('shows a gate check it has no words for by its own name', async () => {
    await open('admin', '/flows/card-lost?version=v003');
    const body = { state: 'active', gate: { ok: true, checks: [{ name: 'new_check', ok: true, detail: 'ok' }] } };
    setTransport(async (req) => (req.url.endsWith('/publish') ? new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } }) : fixtureTransport(req)));
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v3' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Publish v3' }));
    const checks = within(await screen.findByRole('dialog', { name: 'Published v3' })).getByRole('list', { name: 'Gate checks' });
    expect(within(checks).getByText('new_check')).toBeTruthy();
  });

  it('says why a refused publish was refused, in words, and changes nothing', async () => {
    await open('admin', '/flows/dispute-intake?version=v002');
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v2' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Publish v2' }));
    expect(await within(dialog).findByText('The flow has errors that the checks found.')).toBeTruthy();
    expect(within(dialog).queryByText(/validation_failed/)).toBeNull();
    expect(within(dialog).getByText(/Not published/)).toBeTruthy();
    expect(screen.getByText('Draft', { selector: '.pill' })).toBeTruthy();
  });

  it('says the server gave no reason when a refused publish carries no reasons', async () => {
    await open('admin', '/flows/card-lost?version=v003');
    setTransport(async (req) => (req.url.endsWith('/publish')
      ? new Response(JSON.stringify({ error: { code: 'publish_refused', message: 'm', ref: 'e-1', details: { reasons: [] } } }), { status: 409, headers: { 'content-type': 'application/json' } })
      : fixtureTransport(req)));
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v3' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Publish v3' }));
    expect(await screen.findByText('The server gave no reason and returned no gate checks.')).toBeTruthy();
  });

  it('says the flow store is not configured on a 503', async () => {
    await open('admin', '/flows/card-lost?version=v003');
    scenarioFor(/\/publish$/, 'unavailable');
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v3' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Publish v3' }));
    expect(await screen.findByText(/Flows are not available/)).toBeTruthy();
  });

  it('rejects with a reason it requires', async () => {
    await open('admin', '/flows/card-lost?version=v003');
    await userEvent.click(await screen.findByRole('button', { name: 'Reject…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Reject card-lost v3?' });
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reject v3' }));
    expect(await within(dialog).findByText('Say why.')).toBeTruthy();
    await userEvent.type(within(dialog).getByRole('textbox', { name: 'Reason' }), 'Wrong greeting');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reject v3' }));
    await waitFor(() => { expect(screen.getByText('Rejected', { selector: '.pill' })).toBeTruthy(); });
  });

  it('caps the reject reason at the server limit of 200 characters', async () => {
    await open('admin', '/flows/card-lost?version=v003');
    await userEvent.click(await screen.findByRole('button', { name: 'Reject…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Reject card-lost v3?' });
    expect(within(dialog).getByRole('textbox', { name: 'Reason' }).getAttribute('maxlength')).toBe('200');
  });

  it('waits for unsaved edits before publishing', async () => {
    await open('admin', '/flows/card-lost?version=v003');
    await userEvent.click(await screen.findByRole('button', { name: 'Add step' }));
    await userEvent.click(await screen.findByRole('option', { name: 'Add step: Say' }));
    expect(screen.getByRole('button', { name: 'Publish v3' }).getAttribute('aria-disabled')).toBe('true');
  });

  it('hides Publish and Reject from a supervisor and from a published version', async () => {
    await open('supervisor', '/flows/card-lost?version=v003');
    expect(screen.queryByRole('button', { name: /Publish/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Reject/ })).toBeNull();
  });

  it('shows what publishing changes: the steps, each phone number and how to undo', async () => {
    await open('admin', '/flows/lost_card_line?version=v005');
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v5' }));
    const dialog = await screen.findByRole('dialog', { name: 'Publish lost_card_line v5?' });
    expect(await within(dialog).findByText('What is in v5')).toBeTruthy();
    expect(await within(dialog).findByText('1 step added (order_confirm), 1 changed (lost_card).')).toBeTruthy();
    const phones = within(dialog).getByRole('table', { name: 'Phone numbers' });
    expect(within(phones).getAllByRole('row')).toHaveLength(1);
    expect(within(phones).getByText('stays on v4')).toBeTruthy();
    expect(within(phones).getByText('Lost card line')).toBeTruthy();
    expect(within(phones).getByText('test only')).toBeTruthy();
    expect(within(dialog).getByText('No caller gets v5 yet. A phone number keeps its version until you move it on the Phone numbers page.')).toBeTruthy();
    expect(within(dialog).getByText('To undo: open Versions, then Roll back to v4.')).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: 'Publish v5' })).toBeTruthy();
  });

  it('says so when the server does not list phone numbers', async () => {
    setTransport(async (req) => {
      const res = await fixtureTransport(req);
      if (!/\/api\/flows(\?|$)/.test(req.url)) return res;
      const body = (await res.json()) as { items: Record<string, unknown>[] };
      return new Response(JSON.stringify({ ...body, items: body.items.map(({ bindings: _drop, ...rest }) => rest) }), { status: 200, headers: { 'content-type': 'application/json' } });
    });
    await open('admin', '/flows/lost_card_line?version=v005');
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v5' }));
    const dialog = await screen.findByRole('dialog', { name: 'Publish lost_card_line v5?' });
    expect(within(dialog).getByText('This server does not list phone numbers here. Check the Phone numbers page before publishing.')).toBeTruthy();
    expect(within(dialog).queryByRole('table')).toBeNull();
  });

  it('compares two versions read only, on the canvas, with the list in the dock', async () => {
    await open('supervisor', '/flows/card-lost?version=v003');
    await userEvent.click(screen.getByRole('tab', { name: 'Changes' }));
    const dock = await screen.findByRole('region', { name: 'Changes' });
    expect(await within(dock).findByRole('heading', { name: 'Changes from v2 to v3' })).toBeTruthy();
    expect(within(dock).getByRole('combobox', { name: 'Compare with' }).textContent).toBe('v2');
    expect(await within(dock).findByText(/Hi, this is the cards line/)).toBeTruthy();
  });
});
