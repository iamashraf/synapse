import { QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { setTransport, type Transport, type TransportRequest } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser, type FixtureUserKey } from '@/api/fixtures/control';
import { AuthProvider, useSession } from '@/auth';
import { testQueryClient } from '@/test/helpers';
import { RouterProvider, ToastProvider, formatDateTime } from '@/ui';
import { withRoutingFixtures } from './fixtureApi';
import { routing as m } from './routingMessages';
import SettingsScreen from './SettingsScreen';

let lastClient = testQueryClient();
afterEach(() => { setFixtureUser('agent'); });

const Ready = () => (useSession().status === 'ready' ? <SettingsScreen theme="system" onThemeChange={() => undefined} /> : null);

async function open(as: FixtureUserKey, wrap: (base: Transport) => Transport = (b) => b) {
  setFixtureUser(as);
  const seen: TransportRequest[] = [];
  const base = withRoutingFixtures(fixtureTransport);
  setTransport(wrap((r) => { seen.push(r); return base(r); }));
  lastClient = testQueryClient();
  render(
    <QueryClientProvider client={lastClient}>
      <AuthProvider><RouterProvider><ToastProvider><Ready /></ToastProvider></RouterProvider></AuthProvider>
    </QueryClientProvider>,
  );
  await screen.findByRole('heading', { level: 1, name: 'Settings' });
  return seen;
}
const radio = (mode: 0 | 1 | 2) => screen.getByRole('radio', { name: new RegExp(m.modes[mode].name) });
const puts = (seen: TransportRequest[]) => seen.filter((r) => r.method === 'PUT' && r.url === '/api/routing/mode');
const fail = (status: number, code: string): Transport => () => Promise.resolve(new Response(JSON.stringify({ error: { code, message: 'x', ref: 'e-1' } }), { status, headers: { 'Content-Type': 'application/json' } }));

describe('routing panel', () => {
  it.each(['admin', 'supervisor'] as const)('is shown to %s with the current mode and its plain description', async (who) => {
    await open(who);
    expect(await screen.findByRole('heading', { name: m.title })).toBeTruthy();
    await waitFor(() => { expect((radio(0) as HTMLInputElement).checked).toBe(true); });
    expect(screen.getByText(m.modes[1].text)).toBeTruthy();
    expect(screen.getByText(m.neverChanged)).toBeTruthy();
  });

  it('is not shown to an agent, and no routing request is made', async () => {
    const seen = await open('agent');
    expect(screen.queryByRole('heading', { name: m.title })).toBeNull();
    expect(seen.some((r) => r.url === '/api/routing/mode')).toBe(false);
  });

  it('confirms first, then PUTs an integer, and announces the result in a live region', async () => {
    const seen = await open('supervisor');
    await screen.findByRole('heading', { name: m.title });
    await userEvent.click(await screen.findByRole('radio', { name: new RegExp(m.modes[2].name) }));
    await userEvent.click(screen.getByRole('button', { name: m.change }));
    expect(puts(seen)).toHaveLength(0);
    await userEvent.click(screen.getByRole('button', { name: m.confirm(m.modes[2].name) }));
    await waitFor(() => { expect(puts(seen)).toHaveLength(1); });
    expect(JSON.parse(puts(seen)[0]?.body ?? '{}')).toEqual({ mode: 2, version: 0 });
    expect(typeof (JSON.parse(puts(seen)[0]?.body ?? '{}') as { mode: unknown }).mode).toBe('number');
    const live = await screen.findByText(m.saved(m.modes[2].name));
    expect(live.getAttribute('role')).toBe('status');
    expect(live.getAttribute('aria-live')).toBe('polite');
  });

  it('keeps the button blocked until a different mode is picked', async () => {
    await open('admin');
    await screen.findByRole('radio', { name: new RegExp(m.modes[0].name) });
    expect(screen.getByRole('button', { name: m.change }).getAttribute('aria-disabled')).toBe('true');
  });

  it.each([[422, m.problems.refused], [403, m.problems.forbidden]] as const)('shows a %s refusal in the dialog, announces it, and changes nothing shown', async (status, text) => {
    await open('admin', (base) => (r) => (r.method === 'PUT' ? fail(status, 'x')(r) : base(r)));
    await userEvent.click(await screen.findByRole('radio', { name: new RegExp(m.modes[1].name) }));
    await userEvent.click(screen.getByRole('button', { name: m.change }));
    await userEvent.click(screen.getByRole('button', { name: m.confirm(m.modes[1].name) }));
    expect((await screen.findAllByText(text.title)).length).toBeGreaterThan(0);
    expect(screen.getByRole('status').textContent).toContain(text.title);
    expect(screen.queryByText(m.saved(m.modes[1].name))).toBeNull();
  });

  it('shows a retry when the read fails, and a forbidden notice on 403', async () => {
    await open('admin', (base) => (r) => (r.url === '/api/routing/mode' ? fail(500, 'internal')(r) : base(r)));
    expect(await screen.findByText(m.loadFailed.title)).toBeTruthy();
    expect(screen.getByRole('button', { name: m.retry })).toBeTruthy();
  });

  it('shows forbidden on a 403 read', async () => {
    await open('admin', (base) => (r) => (r.url === '/api/routing/mode' ? fail(403, 'forbidden')(r) : base(r)));
    expect(await screen.findByText(m.forbidden.title)).toBeTruthy();
  });

  it('refuses a server answer that is not an integer 0 to 2 (shape check)', async () => {
    await open('admin', (base) => (r) => (r.url === '/api/routing/mode' ? Promise.resolve(new Response(JSON.stringify({ mode: true }), { status: 200, headers: { 'Content-Type': 'application/json' } })) : base(r)));
    expect(await screen.findByText(m.loadFailed.title)).toBeTruthy();
  });

  it('says so when someone else already set the chosen mode while the dialog is open (stale)', async () => {
    let reads = 0;
    const seen = await open('admin', (base) => async (r) => {
      if (r.method !== 'GET' || r.url !== '/api/routing/mode') return base(r);
      reads += 1;
      return new Response(JSON.stringify({ mode: reads === 1 ? 0 : 1, version: reads, changed_by: null, changed_at: null }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
    await userEvent.click(await screen.findByRole('radio', { name: new RegExp(m.modes[1].name) }));
    await userEvent.click(screen.getByRole('button', { name: m.change }));
    await act(async () => { await lastClient.refetchQueries(); });
    expect((await screen.findAllByText(m.alreadySet(m.modes[1].name))).length).toBeGreaterThan(0);
    expect(puts(seen)).toHaveLength(0);
  });

  const state = (mode: number, version: number, by: string | null, at: number | null) => new Response(JSON.stringify({ mode, version, changed_by: by, changed_at: at }), { status: 200, headers: { 'Content-Type': 'application/json' } });

  it('shows who changed the mode last and when, from the server answer', async () => {
    await open('admin', (base) => (r) => (r.method === 'GET' && r.url === '/api/routing/mode' ? Promise.resolve(state(1, 3, 'sam', 1_700_000_000)) : base(r)));
    expect(await screen.findByText(m.lastChange('sam', formatDateTime(1_700_000_000_000)))).toBeTruthy();
    expect(screen.queryByText(m.neverChanged)).toBeNull();
  });

  it('shows the actor and time of a change it just saved', async () => {
    await open('admin');
    await userEvent.click(await screen.findByRole('radio', { name: new RegExp(m.modes[1].name) }));
    await userEvent.click(screen.getByRole('button', { name: m.change }));
    await userEvent.click(screen.getByRole('button', { name: m.confirm(m.modes[1].name) }));
    expect(await screen.findByText(/^Last changed by Fixture user on /)).toBeTruthy();
  });

  it('sends the version it read, not a fixed one', async () => {
    const seen = await open('admin', (base) => (r) => (r.method === 'GET' && r.url === '/api/routing/mode' ? Promise.resolve(state(0, 7, 'sam', 1_700_000_000)) : base(r)));
    await userEvent.click(await screen.findByRole('radio', { name: new RegExp(m.modes[1].name) }));
    await userEvent.click(screen.getByRole('button', { name: m.change }));
    await userEvent.click(screen.getByRole('button', { name: m.confirm(m.modes[1].name) }));
    await waitFor(() => { expect(puts(seen)).toHaveLength(1); });
    expect(JSON.parse(puts(seen)[0]?.body ?? '{}')).toEqual({ mode: 1, version: 7 });
  });

  it('on a 409 says someone else changed it first, closes the dialog, announces it and shows the fresh setting', async () => {
    let reads = 0;
    await open('admin', (base) => (r) => {
      if (r.method === 'PUT') return fail(409, 'conflict')(r);
      if (r.method === 'GET' && r.url === '/api/routing/mode') { reads += 1; return Promise.resolve(reads === 1 ? state(0, 0, null, null) : state(2, 1, 'zed', 1_700_000_000)); }
      return base(r);
    });
    await userEvent.click(await screen.findByRole('radio', { name: new RegExp(m.modes[1].name) }));
    await userEvent.click(screen.getByRole('button', { name: m.change }));
    await userEvent.click(screen.getByRole('button', { name: m.confirm(m.modes[1].name) }));
    expect((await screen.findAllByText(m.conflict.title)).length).toBeGreaterThan(0);
    expect(screen.getAllByRole('status').some((e) => e.textContent?.includes(m.conflict.title))).toBe(true);
    expect(await screen.findByText(m.lastChange('zed', formatDateTime(1_700_000_000_000)))).toBeTruthy();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText(m.saved(m.modes[1].name))).toBeNull();
    expect((radio(2) as HTMLInputElement).checked).toBe(true);
  });
});
