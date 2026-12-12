import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';

const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const sectionOf = (name: string) => screen.findByRole('region', { name });
beforeEach(() => { setFixtureUser('admin'); setTransport(fixtureTransport); });

describe('specialist agents', () => {
  it('lists each agent with its prompt version and tools, flagging state-changing tools', async () => {
    renderApp('/agents');
    expect(await screen.findByRole('heading', { level: 1, name: 'Specialist agents' })).toBeTruthy();
    const lost = await sectionOf('Lost-card agent');
    expect(within(lost).getByText('p-2026-11-01')).toBeTruthy();
    expect(within(lost).getByText('Block card')).toBeTruthy();
    expect(within(lost).getAllByText('Changes data').length).toBe(2);
    expect(within(lost).queryByText('Read card status')).toBeTruthy();
    const hours = await sectionOf('Branch-hours agent');
    expect(within(hours).getByText('Not versioned')).toBeTruthy();
    expect(within(hours).getByText('No tools')).toBeTruthy();
  });

  it('shows a loading region while the catalogue is pending', async () => {
    setTransport((r) => (r.url.startsWith('/api/catalogue') ? new Promise<Response>(() => undefined) : fixtureTransport(r)));
    renderApp('/agents');
    expect(await screen.findByRole('status', { name: 'Loading specialist agents' })).toBeTruthy();
  });

  it('shows empty when the catalogue has no agents', async () => {
    setTransport(async (r) => (r.url.startsWith('/api/catalogue') ? reply(200, { step_types: [], agents: [], tools: [], lines: [], limits: {} }) : fixtureTransport(r)));
    renderApp('/agents');
    expect(await screen.findByText('No specialist agents')).toBeTruthy();
  });

  it('shows forbidden on 403 and an error with a reference on 500', async () => {
    setTransport(async (r) => (r.url.startsWith('/api/catalogue') ? reply(403, { error: { code: 'forbidden', message: 'x' } }) : fixtureTransport(r)));
    const { unmount } = renderApp('/agents');
    expect(await screen.findByText('The specialist agents page is for administrators.')).toBeTruthy();
    unmount();
    setTransport(async (r) => (r.url.startsWith('/api/catalogue') ? reply(500, { error: { code: 'internal', message: 'boom', ref: 'e-5' } }) : fixtureTransport(r)));
    renderApp('/agents');
    expect(await screen.findByText('Could not load the specialist agents.')).toBeTruthy();
    expect(screen.getByText('Error ref e-5')).toBeTruthy();
    expect(screen.queryByText('boom')).toBeNull();
  });

  it('is closed to a supervisor (route guard)', async () => {
    setFixtureUser('supervisor');
    renderApp('/agents');
    expect(await screen.findByText(/specialist agents page/i)).toBeTruthy();
    expect(screen.queryByRole('heading', { level: 1, name: 'Specialist agents' })).toBeNull();
  });
});

describe('studio agents list', () => {
  it('asks the studio for the agent kind only, so agents past the first 100 objects are reachable', async () => {
    const urls: string[] = [];
    setTransport((r) => { urls.push(r.url); return fixtureTransport(r); });
    renderApp('/agents');
    await screen.findByRole('heading', { level: 1, name: 'Specialist agents' });
    await waitFor(() => { expect(urls.some((u) => u.includes('/api/studio/blocks?') && u.includes('kind=agent'))).toBe(true); });
    expect(urls.filter((u) => u.includes('/api/studio/blocks?') && !u.includes('/blocks/')).every((u) => u.includes('kind='))).toBe(true);
  });

  it('says the id is used when the draft already exists, not that the create failed', async () => {
    setTransport((r) => (r.url.includes('/schema') ? Promise.resolve(reply(200, { schema: {}, choices: {}, template: {} }))
      : r.method === 'PUT' && r.url.includes('/draft') ? Promise.resolve(reply(412, { error: { code: 'stale_revision', message: 'x' } })) : fixtureTransport(r)));
    renderApp('/agents');
    await userEvent.click(await screen.findByRole('button', { name: 'New agent' }));
    await userEvent.type(await screen.findByLabelText('Id'), 'card_coach');
    await userEvent.click(screen.getByRole('button', { name: 'Create draft' }));
    expect((await screen.findByRole('alert')).textContent).toBe('That id is already used.');
  });
});
