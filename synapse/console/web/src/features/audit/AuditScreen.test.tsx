import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport, type TransportRequest } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';

const row = (n: number) => ({ ts: `2026-11-15T10:00:${String(n).padStart(2, '0')}.000000Z`, actor: '7', action: 'tools.canary_set', resource: `tool:t${String(n)}`, outcome: 'success', reason: 'ok', call_id: null });
const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } }));
let seen: string[] = [];
let verifyBody: unknown = { status: 'verified', segments: 2, rows: 40, code: null };
const serve = (list: (url: string) => Promise<Response>) => {
  seen = [];
  setTransport((r: TransportRequest) => {
    if (!r.url.startsWith('/api/audit')) return fixtureTransport(r);
    seen.push(r.url);
    return r.url.startsWith('/api/audit/verify') ? json(verifyBody) : list(r.url);
  });
};
const open = () => renderApp('/audit');
const ok = (items: unknown[], extra: object = {}) => { serve(() => json({ items, total: items.length, limit: 25, offset: 0, chain: 'ok', refusals: 'ok', ...extra })); };

beforeEach(() => { setTransport(fixtureTransport); setFixtureUser('supervisor'); });

describe('audit page', () => {
  it('lists time, actor, action, resource and outcome in a labelled table', async () => {
    ok([row(1), row(2)]);
    open();
    const table = await screen.findByRole('table', { name: 'Audit log' });
    for (const h of ['Time', 'Actor', 'Action', 'Resource', 'Outcome']) expect(within(table).getByRole('columnheader', { name: h })).toBeTruthy();
    expect(within(table).getByText('tool:t2')).toBeTruthy();
    expect(await screen.findByRole('heading', { name: 'Audit log', level: 1 })).toBeTruthy();
  });

  it('shows a staff actor by name with the stored id beside it, so a user named worker never reads as the worker', async () => {
    ok([{ ...row(1), actor: '19', actor_name: 'worker' }, { ...row(2), actor: 'worker', actor_name: null }]);
    open();
    const table = await screen.findByRole('table', { name: 'Audit log' });
    const actors = within(table).getAllByRole('row').slice(1).map((r) => within(r).getAllByRole('cell')[1]?.textContent);
    expect(actors.sort()).toEqual(['Untrusted text: worker 19', 'worker']);
  });

  it('shows Unknown for a refusal row whose time was unreadable and still lists the other rows', async () => {
    ok([{ ...row(1), ts: null, action: 'otp_verify', outcome: 'refused' }, row(2)]);
    open();
    const table = await screen.findByRole('table', { name: 'Audit log' });
    expect(within(table).getByText('Unknown')).toBeTruthy();
    expect(within(table).getByText('tool:t2')).toBeTruthy();
  });

  it('fails the whole page on one unreadable row: a gap in a hash-chained log must not pass as the full log', async () => {
    ok([row(1), { ...row(2), outcome: 7 }]);
    open();
    expect(await screen.findByText('The audit log is not available')).toBeTruthy();
    expect(screen.queryByRole('table', { name: 'Audit log' })).toBeNull();
  });

  it('has loading, empty, error and forbidden states', async () => {
    ok([]);
    const a = open();
    expect(await screen.findByRole('status', { name: 'Loading the audit log' })).toBeTruthy();
    expect(await screen.findByText('Nothing has been recorded yet.')).toBeTruthy();
    a.unmount();
    serve(() => json({ error: { code: 'unavailable', message: 'x', ref: 'e-1' } }, 503));
    const b = open();
    expect(await screen.findByText('The audit log is not available')).toBeTruthy();
    expect(screen.queryByText('Nothing has been recorded yet.')).toBeNull();
    b.unmount();
    serve(() => json({ error: { code: 'forbidden', message: 'x' } }, 403));
    open();
    expect(await screen.findByText(/needs a supervisor, an administrator or a superuser/)).toBeTruthy();
  });

  it('filters on the server and goes back to the first page', async () => {
    ok([row(1)]);
    open();
    await screen.findByRole('table', { name: 'Audit log' });
    await userEvent.type(screen.getByLabelText('Action'), 'tools.canary_set');
    await pickOption(userEvent.setup(), screen.getByLabelText('Outcome'), 'refused');
    await userEvent.click(screen.getByRole('button', { name: 'Apply filters' }));
    await waitFor(() => { expect(seen.some((u) => u.includes('action=tools.canary_set') && u.includes('outcome=refused') && u.includes('offset=0'))).toBe(true); });
    expect(seen.every((u) => u.includes('limit=25'))).toBe(true);
  });

  it('filters by call id on the server', async () => {
    ok([row(1)]);
    open();
    await screen.findByRole('table', { name: 'Audit log' });
    await userEvent.type(screen.getByLabelText('Call id', { exact: false }), 'A'.repeat(32));
    await userEvent.click(screen.getByRole('button', { name: 'Apply filters' }));
    await waitFor(() => { expect(seen.some((u) => u.includes(`call_id=${'a'.repeat(32)}`))).toBe(true); });
  });

  it('pages with the server total, and disables Previous on the first page', async () => {
    serve((url) => json({ items: [row(1)], total: 60, limit: 25, offset: Number(new URL(url, 'http://x').searchParams.get('offset')), chain: 'ok', refusals: 'ok' }));
    open();
    await screen.findByText('Rows 1 to 1 of 60');
    expect(screen.getByRole('button', { name: /Previous page/ }).getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: 'Next page' }));
    await waitFor(() => { expect(seen.some((u) => u.includes('offset=25'))).toBe(true); });
    await userEvent.type(screen.getByLabelText('Actor'), 'worker');
    await userEvent.click(screen.getByRole('button', { name: 'Apply filters' }));
    await waitFor(() => { expect(seen.some((u) => u.includes('actor=worker') && u.includes('offset=0'))).toBe(true); });
    expect(seen.some((u) => u.includes('actor=worker') && u.includes('offset=25'))).toBe(false);
  });

  it('shows no pager when there is one page', async () => {
    serve(() => json({ items: [row(1)], total: 1, limit: 25, offset: 0, chain: 'ok', refusals: 'ok' }));
    open();
    await screen.findByRole('table', { name: 'Audit log' });
    expect(screen.queryByRole('button', { name: /Next page/ })).toBeNull();
  });

  it('reports a verified chain, and a broken one, from the Verify chain button', async () => {
    ok([row(1)]);
    open();
    await screen.findByRole('table', { name: 'Audit log' });
    expect(screen.queryByText('Chain verified.')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Verify chain' }));
    expect(await screen.findByText('Chain verified.')).toBeTruthy();
    verifyBody = { status: 'broken', segments: 2, rows: 40, code: 'mac' };
    await userEvent.click(screen.getByRole('button', { name: 'Verify chain' }));
    expect(await screen.findByText('Chain broken.')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('mac');
    verifyBody = { status: 'verified', segments: 2, rows: 40, code: null };
  });

  it('says there is no chain yet when the chain is empty', async () => {
    ok([row(1)]);
    verifyBody = { status: 'empty', segments: 0, rows: 0, code: null };
    open();
    await screen.findByRole('table', { name: 'Audit log' });
    await userEvent.click(screen.getByRole('button', { name: 'Verify chain' }));
    expect(await screen.findByText('No tool-call chain yet.')).toBeTruthy();
    verifyBody = { status: 'verified', segments: 2, rows: 40, code: null };
  });

  it('says when the chain rows are hidden', async () => {
    ok([row(1)], { chain: 'broken' });
    open();
    expect(await screen.findByText('Tool-call rows are hidden.')).toBeTruthy();
  });

  it('warns when call-state refusals could not be read, and only then', async () => {
    ok([row(1)], { refusals: 'unavailable' });
    const first = open();
    expect(await screen.findByText('Refused attempts from call-state are hidden.')).toBeTruthy();
    expect(screen.getByText('Call-state could not be read. Other rows are shown.')).toBeTruthy();
    expect(screen.getByRole('table', { name: 'Audit log' })).toBeTruthy();
    first.unmount();
    for (const refusals of ['ok', 'off']) {
      ok([row(1)], { refusals });
      const again = open();
      await screen.findByRole('table', { name: 'Audit log' });
      expect(screen.queryByText('Refused attempts from call-state are hidden.')).toBeNull();
      again.unmount();
    }
  });

  it('still renders the table when the API sends no refusals field', async () => {
    serve(() => json({ items: [row(1)], total: 1, limit: 25, offset: 0, chain: 'ok' }));
    open();
    expect(await screen.findByRole('table', { name: 'Audit log' })).toBeTruthy();
    expect(screen.queryByText('Refused attempts from call-state are hidden.')).toBeNull();
  });

  it('labels every filter control and the search region', async () => {
    ok([]);
    open();
    await screen.findByRole('search', { name: 'Filter the audit log' });
    for (const l of ['Actor', 'Action', 'Resource', 'Outcome']) expect(screen.getByLabelText(l)).toBeTruthy();
    expect(screen.getByRole('search', { name: 'Filter the audit log' })).toBeTruthy();
  });

  it('renders in fixture mode, with the refusals variants', async () => {
    setTransport(fixtureTransport);
    const first = open();
    expect(await screen.findByRole('table', { name: 'Audit log' })).toBeTruthy();
    expect(screen.getByText('call:~a1b2c3')).toBeTruthy();
    expect(screen.queryByText('Refused attempts from call-state are hidden.')).toBeNull();
    first.unmount();
    const fetchJson = async (url: string, scenario?: TransportRequest['scenario']) => (await fixtureTransport({ method: 'GET', url, headers: {}, body: undefined, signal: new AbortController().signal, scenario })).json() as Promise<{ refusals: string; status: string }>;
    const get = (scenario: 'refusals_unavailable' | 'refusals_off') => fetchJson('/api/audit?limit=25&offset=0', scenario);
    expect((await get('refusals_unavailable')).refusals).toBe('unavailable');
    expect((await get('refusals_off')).refusals).toBe('off');
    expect((await fetchJson('/api/audit/verify')).status).toBe('verified');
  });
});
