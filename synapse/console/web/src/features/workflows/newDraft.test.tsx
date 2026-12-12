import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { fixtureControl, resetWorkflowsFixture, workflowsLayer } from './fixtureApi';

beforeEach(() => {
  resetWorkflowsFixture();
  fixtureControl.stepUpFresh = true;
  setFixtureUser('admin');
  setTransport(async (r) => (await workflowsLayer(r)) ?? fixtureTransport(r));
});

const puts = () => fixtureControl.calls.filter((c) => c.method === 'PUT' && c.url.endsWith('/draft'));

async function create(item: string, dialogName: string, id: string) {
  const user = userEvent.setup();
  renderApp('/workflows');
  await user.click(await screen.findByRole('button', { name: 'New studio object' }));
  await user.click(await screen.findByRole('menuitem', { name: item }));
  const dialog = within(await screen.findByRole('dialog', { name: dialogName }));
  await user.type(dialog.getByLabelText('Id'), id);
  await user.click(dialog.getByRole('button', { name: 'Create draft' }));
  return dialog;
}

describe('a new guardrail, policy or template', () => {
  it.each([['Guardrail', 'guardrail'], ['Policy', 'policy'], ['Template', 'template']])('saves the studio template as a %s draft and opens its page', async (item, kind) => {
    await create(item, `New ${kind}`, 'fresh_one');
    await waitFor(() => { expect(window.location.pathname).toBe(`/workflows/${kind}/fresh_one`); });
    expect(puts()[0]).toMatchObject({ url: `/api/studio/blocks/${kind}/fresh_one/draft`, body: { body: { name: 'fresh_one' } } });
    expect(puts()[0]?.headers).toMatchObject({ 'If-None-Match': '*' });
  }, 30000);

  it('refuses an id that is taken', async () => {
    const dialog = await create('Guardrail', 'New guardrail', 'strict_bank');
    expect(await dialog.findByText('That id is already used.')).toBeTruthy();
    expect(puts()).toHaveLength(0);
  }, 30000);
});

describe('a draft id', () => {
  it('refuses digits like the server does, with the rule in the message', async () => {
    const dialog = await create('Policy', 'New policy', 'policy2');
    expect(await dialog.findByText('Use lowercase letters and underscores, starting with a letter, at most 32.')).toBeTruthy();
    expect(puts()).toHaveLength(0);
  }, 30000);
});

describe('a blank flow', () => {
  it('saves one say step and an end, then opens the flow workspace', async () => {
    await create('Flow', 'New flow', 'front_desk');
    await waitFor(() => { expect(window.location.pathname).toBe('/builder/flows/front_desk'); });
    expect(puts()[0]?.body).toMatchObject({
      body: { schema: 1, flow: 'front_desk', start: 'hello', steps: { hello: { type: 'say', on: { ok: 'bye', timeout: 'bye' } }, bye: { type: 'end' } } },
    });
    expect(puts()[0]?.headers).toMatchObject({ 'If-None-Match': '*' });
  }, 30000);
});
