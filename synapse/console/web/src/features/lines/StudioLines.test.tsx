import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import type { TransportRequest } from '@/api/transport';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { messages } from './messages';

const m = messages.studioLines;
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
/** GET /api/studio/blocks rows: one released flow, two flows not live, one released studio line. */
const row = (kind: string, name: string, live: boolean) => ({
  kind, name, draft_rev: null, latest: { version: 'v001', state: live ? 'active' : 'candidate' }, test: null,
  live: live ? { version: 'v001', sha256: 'a'.repeat(64), disabled: false, regate: false } : null, gate: 'passed',
});
const BLOCKS = [row('flow', 'dispute_desk', true), row('flow', 'card_freeze', false), row('flow', 'lost_card', false), row('binding', 'studio_desk', true), row('guardrail', 'strict_bank', true)];

/** Like the studio: a `kind` in the query filters the rows. */
const byKind = (url: string) => { const k = new URLSearchParams(url.split('?')[1]).get('kind'); return BLOCKS.filter((o) => k === null || o.kind === k); };

let puts: TransportRequest[] = [];
const open = (user: FixtureUserKey, path = '/lines') => {
  puts = [];
  setTransport(async (r) => {
    if (r.url.split('?')[0]?.endsWith('/api/studio/blocks')) return json(200, { items: byKind(r.url), next: null });
    if (r.method === 'PUT' && r.url.endsWith('/api/studio/blocks/binding/disputes/draft')) {
      puts.push(r);
      return json(201, { kind: 'binding', name: 'disputes', rev: 1 });
    }
    return fixtureTransport(r);
  });
  setFixtureUser(user);
  renderApp(path);
};
const studioTable = () => screen.findByRole('table', { name: m.title });

describe('studio lines on the phone numbers page', () => {
  it('lists the studio lines from the studio, each opening in Workflows', async () => {
    open('admin');
    const link = within(await studioTable()).getByRole('link', { name: 'Open studio_desk in Workflows' });
    expect(link.getAttribute('href')).toBe('/workflows/binding/studio_desk');
    expect(within(await studioTable()).getByText('Live v1')).toBeTruthy();
    expect(within(await screen.findByRole('table', { name: 'Phone numbers list' })).queryByText('studio_desk')).toBeNull();
  });

  it('saves a binding draft for a live studio flow only, then opens it in Workflows for the gate', async () => {
    open('admin');
    await userEvent.click(await screen.findByRole('button', { name: m.add }));
    const dialog = await screen.findByRole('dialog');
    const confirm = within(dialog).getByRole('button', { name: m.dialog.confirm });
    expect(confirm.getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(within(dialog).getByRole('combobox', { name: m.dialog.flow }));
    const options = within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.getAttribute('data-value'));
    expect(options).toEqual(['dispute_desk']); // card_freeze and lost_card have no live version
    await userEvent.keyboard('{Escape}');
    await userEvent.type(within(dialog).getByRole('textbox', { name: m.dialog.line }), 'disputes');
    await userEvent.type(within(dialog).getByRole('textbox', { name: m.dialog.label }), 'Disputes');
    expect(within(dialog).getByText(/This saves a draft of studio line disputes, running dispute_desk v1/)).toBeTruthy();
    await userEvent.click(confirm);
    await waitFor(() => { expect(window.location.pathname).toBe('/workflows/binding/disputes'); });
    expect(puts).toHaveLength(1);
    expect(puts[0]?.headers['If-None-Match']).toBe('*');
    expect(JSON.parse(puts[0]?.body ?? '{}')).toEqual({ body: { line: 'disputes', label: 'Disputes', number: null, flow: 'dispute_desk', version: 'v001', exposure: 'test_only' } });
  });

  it('refuses a line ID the studio or the entrypoints would refuse', async () => {
    open('admin');
    await userEvent.click(await screen.findByRole('button', { name: m.add }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByRole('textbox', { name: m.dialog.line }), 'line2');
    expect(within(dialog).getAllByText(m.dialog.lineBad).length).toBeGreaterThan(0);
    expect(within(dialog).getByRole('button', { name: m.dialog.confirm }).getAttribute('aria-disabled')).toBe('true');
  });

  it('shows a supervisor the studio lines without the button to add one', async () => {
    open('supervisor');
    await studioTable();
    expect(screen.queryByRole('button', { name: m.add })).toBeNull();
  });

  it('keeps studio flows out of the registry bind dialog: that bind takes flows/ versions only', async () => {
    open('admin');
    const row = within(await screen.findByRole('table', { name: 'Phone numbers list' })).getAllByRole('row').find((r) => within(r).queryByText('Main line'));
    if (!row) throw new Error('no Main line row');
    await userEvent.click(within(row).getByRole('button', { name: 'Change the version that Main line runs' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('combobox', { name: 'Flow' }));
    const options = within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.getAttribute('data-value'));
    expect(options.length).toBeGreaterThan(0);
    expect(options).not.toContain('dispute_desk');
  });
});

describe('studio lines request', () => {
  it('asks the studio for bindings and for flows, each filtered before paging', async () => {
    const urls: string[] = [];
    setTransport(async (r) => { urls.push(r.url); return r.url.split('?')[0]?.endsWith('/api/studio/blocks') ? json(200, { items: BLOCKS, next: null }) : fixtureTransport(r); });
    setFixtureUser('admin');
    renderApp('/lines');
    await studioTable();
    const lists = urls.filter((u) => u.includes('/api/studio/blocks?'));
    expect(lists.every((u) => u.includes('kind=binding') || u.includes('kind=flow'))).toBe(true);
    expect(lists.some((u) => u.includes('kind=binding'))).toBe(true);
    expect(lists.some((u) => u.includes('kind=flow'))).toBe(true);
  });
});
