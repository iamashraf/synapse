import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setTransport, type Transport } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { FIXTURE_NOW, callList, fixtureCalls, wireCall, wireCallList } from '@/api/fixtures/data';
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
  if (role === 'supervisor') await screen.findAllByTestId(wallTestIds.row);
}
const template = () => {
  const first = fixtureCalls[0];
  if (!first) throw new Error('no fixture');
  return first;
};
// A call that starts now: newest in "Going fine", with no wall row yet (no event carries one).
const started = (id: string, line = 'main') => {
  source.emit('call.started', { ...wireCall({ ...template(), id, line, agent: null, state: 'live', startedAt: new Date(FIXTURE_NOW + 60_000).toISOString() }), overview: undefined });
};
const wall = () => screen.getByRole('region', { name: 'Live calls' });
const rowEls = () => within(wall()).getAllByTestId(wallTestIds.row);
const wallRow = (id: string): HTMLElement => {
  const found = rowEls().find((r) => r.getAttribute('data-call-id') === id);
  if (!found) throw new Error(`no row ${id}`);
  return found;
};
const main = (): HTMLElement => {
  const found = wall().closest<HTMLElement>('.main');
  if (!found) throw new Error('no .main');
  return found;
};
const rowIds = () => rowEls().map((row) => row.getAttribute('data-call-id'));
const group = (name: string) => within(within(wall()).getByRole('region', { name })).getAllByTestId(wallTestIds.row).map((r) => r.getAttribute('data-call-id'));

afterEach(() => {
  vi.useRealTimers();
});

describe('live wall', () => {
  it('puts the calls that need attention first, then the ones going fine, live first then newest', async () => {
    await openWall();
    expect(screen.getByRole('heading', { level: 1, name: 'Live wall' })).toBeTruthy();
    expect(group('Calls that need attention')).toEqual(['a210', '3f9a', 'g8c4']);
    const fine = group('Calls going fine');
    expect(fine.slice(-2)).toEqual(['h9d5', 'i0e6']); // ended last, newest first
    expect(fine.indexOf('h9d5')).toBeGreaterThan(fine.indexOf('b7c4')); // live before ended
    expect(screen.getByText(/^14 calls/)).toBeTruthy();
    expect(screen.getByText(/Updated \d\d:\d\d:\d\d/)).toBeTruthy();
  });

  it('says per row why it needs attention, what it is about, who spoke, the mood, what was raised, what was done and the score', async () => {
    await openWall();
    const angry = wallRow('a210');
    expect(angry.textContent).toContain('Angry for 2 lines.');
    expect(angry.textContent).toContain('Lost card agent has the call. Says the agent keeps repeating itself.');
    expect(within(angry).getByText('Welcome')).toBeTruthy();
    expect(within(angry).getByText('Lost card agent')).toBeTruthy(); // agent ids in plain words
    expect(angry.textContent).toContain('Angry now');
    expect(angry.textContent).toContain('Answer: Weak');
    expect(angry.textContent).toContain('Coach note');
    expect(angry.textContent).toContain('After the call');
    const flagged = wallRow('g8c4');
    expect(flagged.textContent).toContain('Flagged, nobody has opened it.');
    expect(flagged.textContent).toContain('Got angry');
    expect(flagged.textContent).toContain('Coach note × 2');
    expect(flagged.querySelector('.wall-score b')?.textContent).toBe('4');
    const taken = wallRow('d5f1');
    expect(taken.textContent).toContain('A colleague has the call.');
    expect(taken.textContent).toContain('Passed to a person');
    expect(wallRow('i0e6').querySelector('.wall-score')?.className).toContain('tone-warning'); // 3 or lower
    expect(wallRow('h9d5').textContent).toContain('Asked about Saturday hours.');
    expect(wallRow('b7c4').textContent).toContain('All checks fine');
  });

  it('totals the calls and filters by state and line', async () => {
    await openWall();
    const totals = within(screen.getByRole('region', { name: 'Calls in numbers' }));
    expect(totals.getByText('need attention').previousElementSibling?.textContent).toBe('3');
    expect(totals.getByText('average score, 3 reviewed calls').previousElementSibling?.textContent).toBe('4.0 / 5');
    await userEvent.click(within(screen.getByRole('group', { name: 'Show' })).getByRole('button', { name: 'Needs attention' }));
    expect(rowIds()).toEqual(['a210', '3f9a', 'g8c4']);
    await userEvent.click(within(screen.getByRole('group', { name: 'Show' })).getByRole('button', { name: 'Ended' }));
    expect([...rowIds()].sort()).toEqual(['g8c4', 'h9d5', 'i0e6']);
    expect(screen.getByText('3 of 14 calls')).toBeTruthy();
  });

  it('opens the call story from a row link', async () => {
    await openWall();
    const row = wallRow('3f9a');
    expect(row.getAttribute('href')).toBe('/wall/3f9a');
    await userEvent.click(row);
    expect(window.location.pathname).toBe('/wall/3f9a');
  });

  it('shows dashes for nulls, keeps the good rows, and never prints NaN', async () => {
    setFixtureUser('supervisor');
    const good = wireCallList(callList(fixtureCalls)).items;
    const bad = { ...good[0], id: 'nul1', line: null, step: null, agent: null, started_at: null, step_entered_at: null, tier: null, overview: null };
    const ended = { ...bad, id: 'nul2', state: 'ended' };
    const noId = { ...good[0], id: null };
    setTransport(callsAnswer(() => new Response(JSON.stringify({ items: [bad, ended, noId, ...good], next: null }))));
    source = new FakeSource();
    renderApp('/wall', { createSource: () => source });
    await screen.findAllByTestId(wallTestIds.row);
    expect(rowIds()).toContain('nul1');
    expect(screen.getByText('1 entry could not be shown.')).toBeTruthy();
    expect(wallRow('nul1').textContent).toContain('Your role sees the calls but not what the watchers found.');
    expect(screen.queryByTestId(wallTestIds.error)).toBeNull();
    expect(wall().textContent).not.toMatch(/NaN|null|undefined/);
  });

  it('inserts a started call without moving the focused row', async () => {
    await openWall();
    const row = wallRow('7d61');
    row.focus();
    started('n1');
    await waitFor(() => { expect(group('Calls going fine')[0]).toBe('n1'); });
    expect(document.activeElement).toBe(row);
  });

  /** The wall's top edge `top` px below the top of the scroll area (negative: the user scrolled into the list). */
  const wallAt = (top: number) => {
    vi.spyOn(wall(), 'getBoundingClientRect').mockReturnValue(new DOMRect(0, top, 800, 400));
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
    expect(rowIds()).toEqual(expect.arrayContaining(['n1', 'n2']));
    expect(screen.queryByRole('button', { name: /new call/ })).toBeNull();
  });

  it('shows a new call at once when the page is scrolled only as far as the wall (the Floor panels above it)', async () => {
    await openWall();
    Object.defineProperty(main(), 'scrollTop', { configurable: true, writable: true, value: 400 });
    wallAt(120);
    started('n1');
    await waitFor(() => { expect(rowIds()).toContain('n1'); });
    expect(screen.queryByRole('button', { name: /new call/ })).toBeNull();
  });

  it('updates an ended call in place, with its length and reason', async () => {
    await openWall();
    source.emit('call.ended', { id: 'b7c4', at: '2026-11-13T14:03:00Z', reason: 'hangup' });
    await waitFor(() => { expect(within(wallRow('b7c4')).getByTestId(wallTestIds.rowState).getAttribute('data-state')).toBe('ended'); });
    expect(within(wallRow('b7c4')).getByTitle('How long the call ran').textContent).toBe('00:54');
    expect(within(wallRow('b7c4')).getByTestId(wallTestIds.rowState).getAttribute('title')).toBe('Caller hung up');
  });

  it('says why each ended call ended, in plain words, and marks the row for the browser spec', async () => {
    await openWall();
    expect(rowEls()).toHaveLength(fixtureCalls.length);
    const state = (id: string) => within(wallRow(id)).getByTestId(wallTestIds.rowState);
    expect(state('g8c4').getAttribute('title')).toBe('Caller hung up');
    expect(state('h9d5').getAttribute('title')).toBe('Closed by the system');
    expect(state('i0e6').getAttribute('title')).toBe('Timed out');
    expect(state('i0e6').getAttribute('data-reason')).toBe('expired');
    expect(state('a210').getAttribute('data-state')).toBe('live');
    expect(state('a210').getAttribute('title')).toBeNull();
  });

  it('shows the reason of a call that ends live, and a generic Ended for an unknown reason', async () => {
    await openWall();
    source.emit('call.ended', { id: 'b7c4', at: '2026-11-13T14:03:00Z', reason: 'expired' });
    source.emit('call.ended', { id: 'f7b3', at: '2026-11-13T14:03:00Z', reason: 'something_new' });
    await waitFor(() => { expect(within(wallRow('b7c4')).getByTestId(wallTestIds.rowState).getAttribute('title')).toBe('Timed out'); });
    expect(within(wallRow('f7b3')).getByTestId(wallTestIds.rowState).getAttribute('title')).toBe('Ended');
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
    expect(screen.queryByRole('region', { name: 'Live calls' })).toBeNull();
    expect(requested.filter((url) => url.startsWith('/api/calls'))).toEqual([]);
  });

  it('shows the screen forbidden state when the API answers 403', async () => {
    setFixtureUser('supervisor');
    setTransport(callsAnswer(() => new Response('{}', { status: 403 })));
    renderApp('/wall');
    expect(await screen.findByText(/Your role cannot view the live wall/)).toBeTruthy();
  });

  it('dims the list and shows the last fresh time when the stream drops', async () => {
    await openWall();
    source.emit('open');
    source.emit('error');
    await waitFor(() => { expect(wall().className).toContain('stale'); });
    expect(screen.getByText(/Last fresh \d\d:\d\d:\d\d/)).toBeTruthy();
  });

  it('freezes the running timers while the stream is down and resumes after', async () => {
    await openWall();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const times = () => Array.from(document.querySelectorAll('.wall time'), (t) => t.textContent);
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
    expect(marker()?.getAttribute('data-call-id')).toBe('n1');
    await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
    expect(marker()).toBeNull();
    fireEvent.scroll(main());
  });
});
