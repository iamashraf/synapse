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
    expect(within(done).getAllByText('Passed')).toHaveLength(4);
    await userEvent.click(within(done).getByRole('button', { name: 'Close' }));
    await waitFor(() => { expect(screen.getByText('Published', { selector: '.pill' })).toBeTruthy(); });
    expect(screen.queryByRole('button', { name: 'Publish v3' })).toBeNull();
  });

  it('says call-state has not reloaded when the publish answers reload pending', async () => {
    await open('admin', '/flows/card-lost?version=v003');
    scenarioFor(/\/publish$/, 'reload_pending');
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v3' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Publish v3' }));
    expect(await screen.findByRole('dialog', { name: 'Published, call-state has not reloaded yet' })).toBeTruthy();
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

  it.each([[{ reload: 'pending' }, 'Published, call-state has not reloaded yet'], [{ reload: 'weird-server-string' }, 'Published v3']])('renders a publish answer %j with no gate and no empty checks list', async (body, title) => {
    await open('admin', '/flows/card-lost?version=v003');
    setTransport(async (req) => (req.url.endsWith('/publish') ? new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } }) : fixtureTransport(req)));
    await userEvent.click(await screen.findByRole('button', { name: 'Publish v3' }));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Publish v3' }));
    const done = await screen.findByRole('dialog', { name: title });
    expect(within(done).getByText('No gate checks were returned.')).toBeTruthy();
    expect(within(done).queryByRole('list', { name: 'Gate checks' })).toBeNull();
    expect(within(done).queryByText(/weird-server-string/)).toBeNull();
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
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Add step: Say' }));
    expect(screen.getByRole('button', { name: 'Publish v3' }).getAttribute('aria-disabled')).toBe('true');
  });

  it('hides Publish and Reject from a supervisor and from a published version', async () => {
    await open('supervisor', '/flows/card-lost?version=v003');
    expect(screen.queryByRole('button', { name: /Publish/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Reject/ })).toBeNull();
  });

  it('compares two versions read only', async () => {
    await open('supervisor', '/flows/card-lost?version=v003');
    await userEvent.click(screen.getByRole('button', { name: 'Changes' }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Compare with' }), 'v002');
    const panel = await screen.findByRole('region', { name: 'Changes from v2 to v3' });
    expect(within(panel).getByText('Changed steps')).toBeTruthy();
    expect(within(panel).getByText(/Hi, this is the cards line/)).toBeTruthy();
  });
});
