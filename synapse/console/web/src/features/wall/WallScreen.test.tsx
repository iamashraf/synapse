import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setTransport, type Transport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { callList, fixtureCalls, wireCall, wireCallList } from '@/api/fixtures/data';
import { setFixtureUser } from '@/api/fixtures/control';
import type { EventSourceLike } from '@/live';
import { renderApp } from '@/test/helpers';
import { endedReasonText } from './messages';
import { wallTestIds } from './testIds';

type Listener = (event: MessageEvent<string>) => void;
class FakeSource implements EventSourceLike {
  readonly listeners = new Map<string, Listener[]>();
  addEventListener(type: string, listener: Listener): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  close(): void { return undefined; }
  emit(type: string, data: unknown = ''): void {
    const event = new MessageEvent<string>(type, { data: typeof data === 'string' ? data : JSON.stringify(data) });
    act(() => {
      this.listeners.get(type)?.forEach((listener) => { listener(event); });
    });
  }
}

/** Answers /api/calls with `answer` (and records the asks); everything else comes from the fixtures. */
function callsAnswer(answer: () => Response, asked: string[] = []): Transport {
  return (req) => {
    if (!req.url.startsWith('/api/calls')) return fixtureTransport(req);
    asked.push(req.url);
    return Promise.resolve(answer());
  };
}

let source: FakeSource;
async function openWall(role: 'supervisor' | 'agent' = 'supervisor') {
  setFixtureUser(role);
  source = new FakeSource();
  renderApp('/wall', { createSource: () => source });
  if (role === 'supervisor') await screen.findByRole('table', { name: 'Live calls' });
}
const template = () => {
  const first = fixtureCalls[0];
  if (!first) throw new Error('no fixture');
  return first;
};
const started = (id: string, line = 'main') => { source.emit('call.started', wireCall({ ...template(), id, line, agent: null, state: 'live' })); };
const table = () => screen.getByRole('table', { name: 'Live calls' });
const wallRow = (rows: HTMLElement[], id: string): HTMLElement => {
  const found = rows.find((r) => r.getAttribute('data-call-id') === id);
  if (!found) throw new Error(`no row ${id}`);
  return found;
};
const main = (): HTMLElement => {
  const found = table().closest<HTMLElement>('.main');
  if (!found) throw new Error('no .main');
  return found;
};
const rowIds = () => within(table()).getAllByRole('row').slice(1).map((row) => row.getAttribute('data-call-id'));

afterEach(() => {
  vi.useRealTimers();
});

describe('live wall', () => {
  it('shows line, flow, step and agent as plain text, not as untrusted caller text', async () => {
    await openWall();
    const row = within(table()).getAllByRole('row')[1];
    expect(row?.textContent).not.toContain('Untrusted text');
  });

  it('shows a Call pill on voice rows and a Chat pill on chat rows', async () => {
    await openWall();
    const rows = within(table()).getAllByRole('row');
    const rowOf = (id: string) => rows.find((r) => r.getAttribute('data-call-id') === id) ?? document.body;
    expect(within(rowOf('a210')).getByText('Call')).toBeTruthy();
    expect(within(rowOf('k1c7')).getByText('Chat')).toBeTruthy();
  });

  it('renders the fixture calls with the contract columns and the page header', async () => {
    await openWall();
    expect(screen.getByRole('heading', { level: 1, name: 'Floor' })).toBeTruthy();
    const tbl = table();
    expect(within(tbl).getAllByRole('columnheader').map((h) => h.textContent)).toEqual(['Call', 'Type', 'Line', 'Flow', 'Step', 'Handled by', 'Time', 'In step', 'Verification']);
    expect(rowIds()).toEqual(fixtureCalls.map((c) => c.id));
    const first = within(tbl).getAllByRole('row')[1];
    expect(first?.textContent).toContain('card-lost@v002');
    expect(first?.textContent).toContain('lost-card-agent');
    expect(first?.textContent).toContain('Verified');
    expect(within(tbl).getAllByText('Not verified').length).toBeGreaterThan(0);
    expect(screen.getByText(/14 calls/)).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Calls' })).toBeTruthy();
    expect(screen.getByText('Arrow keys move between rows. Enter opens detail.')).toBeTruthy();
    expect(screen.getByText(/Updated \d\d:\d\d:\d\d/)).toBeTruthy();
  });

  it('shows dashes and Unknown for nulls, keeps the good rows, and never prints NaN', async () => {
    setFixtureUser('supervisor');
    const good = wireCallList(callList(fixtureCalls)).items;
    const bad = { ...good[0], id: 'nul1', step: null, step_type: null, agent: null, started_at: null, step_entered_at: null, tier: null };
    const ended = { ...bad, id: 'nul2', state: 'ended' };
    const noId = { ...good[0], id: null };
    setTransport(callsAnswer(() => new Response(JSON.stringify({ items: [bad, ended, noId, ...good], next: null }))));
    source = new FakeSource();
    renderApp('/wall', { createSource: () => source });
    await screen.findByRole('table', { name: 'Live calls' });
    expect(rowIds()).toEqual(['nul1', 'nul2', ...fixtureCalls.map((c) => c.id)]);
    expect(screen.getByText('1 entry could not be shown.')).toBeTruthy();
    const row = within(table()).getAllByRole('row')[1];
    expect(row?.textContent).toContain('Unknown');
    // A nulled step or time is a dash in its cell, never the "Could not load" error state.
    expect(screen.queryByTestId(wallTestIds.error)).toBeNull();
    expect(screen.queryByText(/Could not load/)).toBeNull();
    expect(row?.textContent).toContain('-');
    expect(row?.textContent).not.toContain('NaN');
    expect(table().textContent).not.toContain('NaN');
    await userEvent.click(within(table()).getByRole('columnheader', { name: /In step/ }));
    expect(table().textContent).not.toContain('NaN');
  });

  it('shows a dash for a null line, flow and version, with no error state and no NaN', async () => {
    setFixtureUser('supervisor');
    const good = wireCallList(callList(fixtureCalls)).items;
    const bad = { ...good[0], id: 'nul1', line: null, flow: null, version: null };
    setTransport(callsAnswer(() => new Response(JSON.stringify({ items: [bad, ...good], next: null }))));
    source = new FakeSource();
    renderApp('/wall', { createSource: () => source });
    await screen.findByRole('table', { name: 'Live calls' });
    const cells = within(wallRow(within(table()).getAllByRole('row'), 'nul1')).getAllByRole('cell');
    expect(cells[2]?.textContent).toBe('-');
    expect(cells[3]?.textContent).toBe('-');
    expect(screen.queryByTestId(wallTestIds.error)).toBeNull();
    expect(table().textContent).not.toMatch(/NaN|null|undefined/);
    source.emit('call.started', { ...bad, id: 'nul2' });
    await waitFor(() => { expect(rowIds()).toContain('nul2'); });
  });

  it('moves with arrow keys, Home and End, and opens a call with Enter', async () => {
    await openWall();
    const rows = within(table()).getAllByRole('row').slice(1);
    rows[0]?.focus();
    await userEvent.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(rows[1]);
    await userEvent.keyboard('{End}');
    expect(document.activeElement).toBe(rows.at(-1));
    await userEvent.keyboard('{Home}');
    expect(document.activeElement).toBe(rows[0]);
    await userEvent.keyboard('{ArrowDown}{Enter}');
    expect(window.location.pathname).toBe('/wall/3f9a');
  });

  it('inserts a started call at the top without moving the focused or selected row', async () => {
    await openWall();
    const row = within(table()).getAllByRole('row')[3];
    row?.focus();
    started('n1');
    await screen.findByText('n1');
    expect(rowIds()[0]).toBe('n1');
    expect(document.activeElement).toBe(row);
    expect(row?.getAttribute('aria-current')).toBe('true');
  });

  /** The wall's top edge `top` px below the top of the scroll area (negative: the user scrolled into the list). */
  const wallAt = (top: number) => {
    const wall = table().closest<HTMLElement>('.wall');
    if (!wall) throw new Error('no .wall');
    vi.spyOn(wall, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, top, 800, 400));
    vi.spyOn(main(), 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1000, 700));
  };

  it('holds new calls behind a "N new" chip while the user is scrolled down', async () => {
    await openWall();
    const scroller = main();
    Object.defineProperty(scroller, 'scrollTop', { configurable: true, writable: true, value: 120 });
    wallAt(-50);
    started('n1');
    started('n2');
    const chip = await screen.findByRole('button', { name: 'Show 2 new calls' });
    expect(chip.textContent).toBe('2 new');
    expect(rowIds()).not.toContain('n1');
    await userEvent.click(chip);
    expect(rowIds().slice(0, 2)).toEqual(['n2', 'n1']);
    expect(screen.queryByRole('button', { name: /new call/ })).toBeNull();
  });

  it('shows a new call at once when the page is scrolled only as far as the wall (the Floor panels above it)', async () => {
    await openWall();
    Object.defineProperty(main(), 'scrollTop', { configurable: true, writable: true, value: 400 });
    wallAt(120); // the wall's top is in view: nothing the user reads moves
    started('n1');
    await screen.findByText('n1');
    expect(rowIds()[0]).toBe('n1');
    expect(screen.queryByRole('button', { name: /new call/ })).toBeNull();
  });

  it('updates an ended call in place and filters by state', async () => {
    await openWall();
    source.emit('call.ended', { id: 'b7c4', at: '2026-11-13T14:03:00Z', reason: 'hangup' });
    await waitFor(() => { expect(screen.getAllByText('Ended').length).toBeGreaterThan(1); });
    expect(rowIds()).toEqual(fixtureCalls.map((c) => c.id));
    await userEvent.click(screen.getByRole('button', { name: 'Ended' }));
    expect(rowIds()).toEqual(['b7c4', 'g8c4', 'h9d5', 'i0e6']);
    await userEvent.click(screen.getByRole('button', { name: 'Live' }));
    expect(rowIds()).not.toContain('b7c4');
    expect(rowIds()).toHaveLength(10);
  });

  it('an ended row is as long as the call ran, from the call.ended time, not up to its last step', async () => {
    await openWall();
    source.emit('call.ended', { id: 'b7c4', at: '2026-11-13T14:03:00Z', reason: 'hangup' }); // started 14:02:06, its only step at the start
    const row = () => within(table()).getAllByRole('row').find((r) => r.getAttribute('data-call-id') === 'b7c4') ?? document.body;
    await waitFor(() => { expect(within(row()).getByTitle('How long the call ran').textContent).toBe('00:54'); });
  });

  it('says why each ended call ended, in plain words, and marks the row for the browser spec', async () => {
    await openWall();
    const rows = within(table()).getAllByTestId(wallTestIds.row);
    expect(rows).toHaveLength(fixtureCalls.length);
    const state = (id: string) => within(wallRow(rows, id)).getByTestId(wallTestIds.rowState);
    expect(state('g8c4').getAttribute('title')).toBe('Caller hung up');
    expect(state('h9d5').getAttribute('title')).toBe('Closed by the system');
    expect(state('i0e6').getAttribute('title')).toBe('Timed out');
    expect(state('i0e6').getAttribute('data-reason')).toBe('expired');
    expect(state('a210').getAttribute('data-state')).toBe('live');
    expect(state('a210').getAttribute('title')).toBeNull();
    expect(within(rows[0] ?? document.body).getByTestId(wallTestIds.rowStep).textContent).toBe('assist');
    expect(rows[0]?.getAttribute('data-call-id')).toMatch(/^[0-9a-z]+$/);
  });

  it('shows the reason of a call that ends live, and a generic Ended for an unknown reason', async () => {
    await openWall();
    source.emit('call.ended', { id: 'b7c4', at: '2026-11-13T14:03:00Z', reason: 'expired' });
    source.emit('call.ended', { id: 'f7b3', at: '2026-11-13T14:03:00Z', reason: 'something_new' });
    const row = (id: string) => wallRow(within(table()).getAllByTestId(wallTestIds.row), id);
    await waitFor(() => { expect(within(row('b7c4')).getByTestId(wallTestIds.rowState).getAttribute('title')).toBe('Timed out'); });
    expect(within(row('f7b3')).getByTestId(wallTestIds.rowState).getAttribute('title')).toBe('Ended');
  });

  it('words every ended reason', () => {
    expect([endedReasonText('hangup'), endedReasonText('closed'), endedReasonText('expired'), endedReasonText('x'), endedReasonText(null)]).toEqual([
      'Caller hung up', 'Closed by the system', 'Timed out', 'Ended', 'Ended',
    ]);
    expect(endedReasonText('toString')).toBe('Ended');
    expect([endedReasonText('hangup', 'chat'), endedReasonText('closed', 'chat'), endedReasonText('hangup', 'voice')]).toEqual(['Customer ended the chat', 'Closed by the system', 'Caller hung up']);
  });

  it.each([
    ['dependency_down', 'Live calls are unavailable'],
    ['not_configured', 'Call records are not available'],
    ['internal', 'Could not load live calls.'],
  ])('shows the right error text for %s, with retry, ref and code', async (code, title) => {
    setFixtureUser('supervisor');
    setTransport(callsAnswer(() => new Response(JSON.stringify({ error: { code, message: 'x', ref: 'e-55' } }), { status: 503 })));
    renderApp('/wall', { createSource: () => new FakeSource() });
    const box = await screen.findByTestId(wallTestIds.error, undefined, { timeout: 5000 });
    expect(box.getAttribute('data-code')).toBe(code);
    expect(box.textContent).toContain(title);
    expect(box.textContent).toContain('e-55');
    expect(within(box).getByRole('button', { name: /try again/i })).toBeTruthy();
    if (code === 'dependency_down') expect(box.textContent).toContain('Calls in progress are not affected.');
    if (code === 'not_configured') expect(box.textContent).toContain('The console cannot reach call records: the stack is not configured. Check the staff token.');
  });

  it('shows the empty state', async () => {
    setFixtureUser('supervisor');
    setTransport(callsAnswer(() => new Response(JSON.stringify(wireCallList(callList([]))))));
    renderApp('/wall');
    expect(await screen.findByText('No live calls')).toBeTruthy();
  });

  it('shows the error state with a retry', async () => {
    setFixtureUser('supervisor');
    setTransport(callsAnswer(() => new Response('{}', { status: 500 })));
    renderApp('/wall');
    expect((await screen.findByRole('alert')).textContent).toContain('Could not load live calls.');
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
  });

  it('gives a role without calls.watch no data', async () => {
    const requested: string[] = [];
    setTransport(callsAnswer(() => new Response('{}', { status: 500 }), requested));
    await openWall('agent');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.queryByRole('table')).toBeNull();
    expect(requested.filter((url) => url.startsWith('/api/calls'))).toEqual([]);
  });

  it('shows the screen forbidden state when the API answers 403', async () => {
    setFixtureUser('supervisor');
    setTransport(callsAnswer(() => new Response('{}', { status: 403 })));
    renderApp('/wall');
    expect(await screen.findByText(/Your role cannot view the live wall/)).toBeTruthy();
  });

  it('dims the table and shows the last fresh time when the stream drops', async () => {
    await openWall();
    source.emit('open');
    source.emit('error');
    const region = await screen.findByRole('table', { name: 'Live calls' });
    await waitFor(() => { expect(region.parentElement?.className).toContain('stale'); });
    expect(screen.getByText(/Last fresh \d\d:\d\d:\d\d/)).toBeTruthy();
  });

  it('freezes the running timers while the stream is down and resumes after', async () => {
    await openWall();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const times = () => Array.from(document.querySelectorAll('tbody time'), (t) => t.textContent);
    source.emit('open');
    source.emit('error');
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    const held = times();
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(times()).toEqual(held);
    source.emit('open');
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(times()).not.toEqual(held);
  });

  it('announces arrivals in one polite region at most once per 5 seconds', async () => {
    await openWall();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const region = screen.getByRole('status', { name: 'Live call updates' });
    expect(region.getAttribute('aria-live')).toBe('polite');
    started('n1', 'cards');
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(region.textContent).toBe('New call n1 on cards');
    started('n2');
    started('n3');
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(region.textContent).toBe('New call n1 on cards');
    await act(async () => { await vi.advanceTimersByTimeAsync(4100); });
    expect(region.textContent).toBe('2 new calls');
  });

  it('fades a new row once, then clears the marker after 2.4 s', async () => {
    await openWall();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    started('n1');
    const marker = () => document.querySelector('.wall-fresh');
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(marker()?.textContent).toBe('n1');
    await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
    expect(marker()).toBeNull();
    fireEvent.scroll(main());
  });
});
