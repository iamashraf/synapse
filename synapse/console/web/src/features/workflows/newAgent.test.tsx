import { screen, within } from '@testing-library/react';
import userEvent, { type UserEvent } from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { fixtureControl, resetWorkflowsFixture, workflowsLayer } from './fixtureApi';
import { messages as m } from './messages';

beforeEach(() => {
  resetWorkflowsFixture();
  fixtureControl.stepUpFresh = true;
  setFixtureUser('admin');
  setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
});

const table = () => screen.findByRole('table', { name: 'Studio specialists' });
const puts = () => fixtureControl.calls.filter((c) => c.method === 'PUT' && c.url.endsWith('/draft'));
const act = async (user: UserEvent, label: string) => {
  await user.click(await screen.findByRole('button', { name: 'Actions for v1' }));
  await user.click(within(await screen.findByRole('menu', { name: 'Actions for v1' })).getByRole('menuitem', { name: label }));
  await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: label }));
};

// The Specialist agents screen end to end: it lives here because it drives this feature's fixture studio.
describe('studio specialists', () => {
  it('lists each with its title and stage, linking to its lifecycle', async () => {
    renderApp('/agents');
    const row = within(await table()).getByRole('link', { name: 'Card helper' });
    expect(row.getAttribute('href')).toBe('/workflows/agent/card_helper');
    expect(within(await table()).getByText('Live v1')).toBeTruthy();
    expect(within(await table()).getByText('Test v2')).toBeTruthy();
  });

  it('refuses a malformed or used id, with the reason on the field', async () => {
    const user = userEvent.setup();
    renderApp('/agents');
    await table();
    await user.click(screen.getByRole('button', { name: 'New agent' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New specialist agent' }));
    await user.type(dialog.getByLabelText('Id'), 'Card 1');
    await user.click(dialog.getByRole('button', { name: 'Create draft' }));
    expect(dialog.getByText(/starting with a letter/)).toBeTruthy();
    await user.clear(dialog.getByLabelText('Id'));
    await user.type(dialog.getByLabelText('Id'), 'card_helper');
    await user.click(dialog.getByRole('button', { name: 'Create draft' }));
    expect(dialog.getByText('That id is already used.')).toBeTruthy();
    expect(puts()).toEqual([]);
  });

  it('takes a new specialist from create through test, publish, gate, test and live', async () => {
    const user = userEvent.setup();
    renderApp('/agents');
    await table();
    await user.click(screen.getByRole('button', { name: 'New agent' }));
    await user.type(within(await screen.findByRole('dialog')).getByLabelText('Id'), 'card_coach');
    await user.click(screen.getByRole('button', { name: 'Create draft' }));
    const title = await screen.findByLabelText('Title');
    expect(puts()[0]?.headers['If-None-Match']).toBe('*');

    // the server's problem lands on the field
    await user.click(screen.getByRole('button', { name: 'Test draft' }));
    await screen.findByText('A title is needed.', { selector: '.err' });
    expect(title.getAttribute('aria-invalid')).toBe('true');

    await user.type(title, 'Card coach');
    expect(screen.getByRole('button', { name: 'Publish' }).getAttribute('aria-disabled')).toBe('true');
    await user.click(screen.getByRole('button', { name: 'Save draft' }));
    await screen.findByText('Draft saved.');
    expect(screen.queryByText('1 problem found')).toBeNull();
    expect(puts()[1]?.headers['If-Match']).toBe('"1"');
    expect(puts()[1]?.body).toMatchObject({ body: { name: 'card_coach', title: 'Card coach' } });

    await user.click(screen.getByRole('button', { name: 'Publish' }));
    await screen.findByTestId('wf-version-v001');
    await act(user, 'Run gate');
    await screen.findAllByText('Gate passed');
    await act(user, 'Promote to test');
    await screen.findAllByText('Test v1');
    await user.click(screen.getByRole('button', { name: 'Show the flows that use this specialist' }));
    await screen.findByText(/main_line/);
    await act(user, 'Promote to live');
    expect((await screen.findAllByText('Live v1')).length).toBeGreaterThan(0);
  }, 30000);

  it('asks before unsaved edits are left behind', async () => {
    const user = userEvent.setup();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const reloads = () => window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
    renderApp('/agents');
    await table();
    await user.click(screen.getByRole('button', { name: 'New agent' }));
    await user.type(within(await screen.findByRole('dialog')).getByLabelText('Id'), 'card_coach');
    await user.click(screen.getByRole('button', { name: 'Create draft' }));
    const title = await screen.findByLabelText('Title');
    expect(reloads()).toBe(true);

    await user.type(title, 'Card coach');
    expect(reloads()).toBe(false);
    const back = screen.getByRole('link', { name: m.detail.back });
    await user.click(back);
    expect(window.location.pathname).toBe('/workflows/agent/card_coach');
    window.history.back();
    await vi.waitFor(() => { expect(confirm).toHaveBeenCalledTimes(2); });
    expect(window.location.pathname).toBe('/workflows/agent/card_coach');

    confirm.mockReturnValue(true);
    await user.click(back);
    expect(window.location.pathname).toBe('/workflows');
    expect(reloads()).toBe(true);
    confirm.mockRestore();
  });
});
