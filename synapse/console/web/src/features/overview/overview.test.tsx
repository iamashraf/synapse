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

// admin+supervisor holds cost, quality and audit; a plain admin no longer does (Monitor is supervisor-only).
beforeEach(() => { setFixtureUser('admin+supervisor'); serve(); });

/** An admin session whose permission set is cut down, as a superuser's is (no cost.read, reviews.read, tools.read). */
const asRole = (without: readonly string[], seen: string[] = []) => {
  setTransport(async (r) => {
    const path = r.url.split('?')[0] ?? '';
    seen.push(path);
    if (path === '/api/me') {
      const me = (await (await fixtureTransport(r)).json()) as { permissions: string[] };
      return reply(200, { ...me, permissions: me.permissions.filter((p) => !without.includes(p)) });
    }
    return (await overviewLayer(r)) ?? fixtureTransport(r);
  });
  return seen;
};

describe('overview gates each card by permission', () => {
  it.each([
    ['cost.read', 'LLM cost, last 7 days', '/api/cost'],
    ['reviews.read', 'Quality', '/api/reviews'],
    ['audit.read', 'Recent audit', '/api/audit'],
    ['lines.read', 'Phone numbers', '/api/lines'],
  ])('without %s: no %s card and no request to %s', async (perm, card, path) => {
    const seen = asRole([perm]);
    renderApp('/overview');
    await screen.findByRole('region', { name: 'Flows' });
    expect(screen.queryByRole('region', { name: card })).toBeNull();
    expect(seen).not.toContain(path);
  });

  it('a superuser-like role keeps Flows, Phone numbers, Agents, Needs attention and Audit only', async () => {
    const seen = asRole(['cost.read', 'reviews.read', 'tools.read']);
    renderApp('/overview');
    await screen.findByRole('table', { name: 'Recent audit rows' });
    expect(screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent)).toEqual(['Flows', 'Phone numbers', 'Specialist agents', 'Needs attention', 'Recent audit']);
    expect(seen.filter((p) => p === '/api/cost' || p === '/api/reviews')).toEqual([]);
  });
});

describe('overview for a plain admin', () => {
  // ADR 0157: admin holds the superuser's audit.read, so its one Monitor card is the audit
  it('shows no cost or quality card and makes no request for them, but shows the recent audit', async () => {
    setFixtureUser('admin');
    const seen: string[] = [];
    setTransport(async (r) => { seen.push(r.url.split('?')[0] ?? ''); return (await overviewLayer(r)) ?? fixtureTransport(r); });
    renderApp('/overview');
    await screen.findByRole('region', { name: 'Flows' });
    for (const name of ['LLM cost, last 7 days', 'Quality']) expect(screen.queryByRole('region', { name })).toBeNull();
    expect(await screen.findByRole('region', { name: 'Recent audit' })).toBeTruthy();
    expect(seen.filter((p) => ['/api/cost', '/api/reviews'].includes(p))).toEqual([]);
  });
});

describe('overview', () => {
  it('shows every card for a supervisor-admin, each linking to its page', async () => {
    renderApp('/overview');
    expect(await screen.findByRole('heading', { level: 1, name: 'Overview' })).toBeTruthy();
    for (const [name, to] of [['Flows', '/flows'], ['Phone numbers', '/lines'], ['Specialist agents', '/agents'], ['LLM cost, last 7 days', '/cost'], ['Quality', '/quality'], ['Recent audit', '/audit']] as const) {
      const card = await screen.findByRole('region', { name });
            expect(within(card).getByRole('link').getAttribute('href')).toBe(to);
    }
    expect(await screen.findByText('$4.37')).toBeTruthy();
    expect(await screen.findByRole('table', { name: 'Recent audit rows' })).toBeTruthy();
    expect(screen.getByText('Console API healthy, plain HTTP demo mode')).toBeTruthy(); // the fixture health sends dev_banner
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

  it('shows Unknown for an audit row whose time was unreadable and keeps the card', async () => {
    serve((p) => (p === '/api/audit' ? reply(200, { items: [{ ts: null, actor: 'callstate', action: 'otp_verify', outcome: 'refused' }], total: 1, chain: 'ok' }) : undefined));
    renderApp('/overview');
    const table = await screen.findByRole('table', { name: 'Recent audit rows' });
    expect(within(table).getByText('Unknown')).toBeTruthy();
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
