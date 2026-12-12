import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { messages } from './messages';

describe('studio flows on the call flows page', () => {
  it('lists the flows built in the studio, read from the studio and opening in Workflows, apart from flows/', async () => {
    const row = (kind: string, name: string, live: boolean) => ({
      kind, name, draft_rev: null, latest: { version: 'v001', state: live ? 'active' : 'candidate' }, test: null,
      live: live ? { version: 'v001', sha256: 'a'.repeat(64), disabled: false, regate: false } : null, gate: null,
    });
    const items = [row('flow', 'dispute_desk', true), row('flow', 'lost_card', false), row('guardrail', 'strict_bank', true)];
    setTransport((r) => (r.url.split('?')[0]?.endsWith('/api/studio/blocks')
      ? Promise.resolve(new Response(JSON.stringify({ items, next: null }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      : fixtureTransport(r)));
    setFixtureUser('admin');
    renderApp('/flows');
    const table = await screen.findByRole('table', { name: messages.studio.title });
    expect(within(table).getByRole('link', { name: 'Open dispute_desk in Workflows' }).getAttribute('href')).toBe('/workflows/flow/dispute_desk');
    expect(within(table).getByText('Live v1')).toBeTruthy();
    expect(within(table).getByRole('link', { name: 'Open lost_card in Workflows' })).toBeTruthy(); // a candidate shows too, not live
    expect(within(table).queryByText('strict_bank')).toBeNull(); // flows only
    expect(within(await screen.findByRole('table', { name: messages.tableLabel })).queryByText('dispute_desk')).toBeNull();
  });
});

describe('studio flows request', () => {
  it('asks the studio for the flow kind only, so flows past the first 100 objects are reachable', async () => {
    const urls: string[] = [];
    const items = [{ kind: 'flow', name: 'dispute_desk', draft_rev: 1, latest: null, test: null, live: null, gate: null }];
    setTransport((r) => {
      urls.push(r.url);
      return r.url.split('?')[0]?.endsWith('/api/studio/blocks')
        ? Promise.resolve(new Response(JSON.stringify({ items, next: null }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
        : fixtureTransport(r);
    });
    setFixtureUser('admin');
    renderApp('/flows');
    await screen.findByRole('table', { name: messages.studio.title });
    const lists = urls.filter((u) => u.includes('/api/studio/blocks?'));
    expect(lists.length).toBeGreaterThan(0);
    expect(lists.every((u) => u.includes('kind=flow'))).toBe(true);
  });
});
