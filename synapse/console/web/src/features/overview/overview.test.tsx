import { screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { overviewLayer } from './fixtureApi';

const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
/** Fixture API plus the overview layer, with `override` answering first. */
const serve = (override: (path: string) => Response | undefined = () => undefined) => {
  setTransport(async (r) => override(r.url.split('?')[0] ?? '') ?? (await overviewLayer(r)) ?? fixtureTransport(r));
};
const forbidden = () => reply(403, { error: { code: 'forbidden', message: 'x', ref: 'e-9' } });

beforeEach(() => { setFixtureUser('admin'); serve(); });

describe('overview', () => {
  it('shows every card for an admin, each linking to its page', async () => {
    renderApp('/overview');
    expect(await screen.findByRole('heading', { level: 1, name: 'Overview' })).toBeTruthy();
    for (const [name, to] of [['Flows', '/flows'], ['Phone numbers', '/lines'], ['Specialist agents', '/agents'], ['LLM cost, last 7 days', '/cost'], ['Quality', '/quality'], ['Recent audit', '/audit']] as const) {
      const card = await screen.findByRole('region', { name });
            expect(within(card).getByRole('link').getAttribute('href')).toBe(to);
    }
    expect(await screen.findByText('$4.37')).toBeTruthy();
    expect(await screen.findByRole('table', { name: 'Recent audit rows' })).toBeTruthy();
    expect(screen.getByText('Console API healthy')).toBeTruthy();
  });

  it('asks for no call, queue or alert data (the admin role does not hold it)', async () => {
    const seen: string[] = [];
    serve((p) => { seen.push(p); return undefined; });
    renderApp('/overview');
    await screen.findByText('$4.37');
    expect(seen.filter((p) => /\/api\/(calls|queue|alerts)/.test(p))).toEqual([]);
  });

  it('shows the forbidden state in a card whose route answers 403, and the rest still render', async () => {
    serve((p) => (p === '/api/cost' ? forbidden() : undefined));
    renderApp('/overview');
    expect(await screen.findByText(/LLM cost, last 7 days needs a role you do not hold/)).toBeTruthy();
    expect(await screen.findByRole('table', { name: 'Recent audit rows' })).toBeTruthy();
  });

  it('shows an error with retry, not raw text, when a route fails', async () => {
    serve((p) => (p === '/api/audit' ? reply(500, { error: { code: 'internal', message: 'stack trace here', ref: 'e-1' } }) : undefined));
    renderApp('/overview');
    expect(await screen.findByText('Recent audit is not available')).toBeTruthy();
    expect(screen.queryByText(/stack trace/)).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Try again' }).length).toBeGreaterThan(0);
  });

  it('shows unpriced, never $0, when a model has no price', async () => {  // mutant: null as 0
    serve((p) => (p === '/api/cost' ? reply(200, { roles: [], total_usd: null, unpriced: true }) : undefined));
    renderApp('/overview');
    expect(await screen.findByText('A model has no price, so there is no total.')).toBeTruthy();
    expect(screen.queryByText(/\$0/)).toBeNull();
  });

  it('shows the empty state for an empty audit log', async () => {
    serve((p) => (p === '/api/audit' ? reply(200, { items: [], total: 0, chain: 'ok' }) : undefined));
    renderApp('/overview');
    expect(await screen.findByText('No audit rows')).toBeTruthy();
  });

  it('shows a loading region while a card waits', async () => {
    setTransport((r) => (r.url.startsWith('/api/cost') ? new Promise<Response>(() => undefined) : fixtureTransport(r)));
    renderApp('/overview');
    expect(await screen.findByRole('status', { name: 'Loading LLM cost, last 7 days' })).toBeTruthy();
  });

  it('is closed to a supervisor (route guard)', async () => {
    setFixtureUser('supervisor');
    renderApp('/overview');
    expect(await screen.findByText(/overview page/i)).toBeTruthy();
    expect(screen.queryByRole('heading', { level: 1, name: 'Overview' })).toBeNull();
  });
});
