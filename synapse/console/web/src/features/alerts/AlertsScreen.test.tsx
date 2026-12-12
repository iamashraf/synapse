import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport, type Me, type TransportRequest } from '@/api';
import { resetFixtureApprovals } from '@/api/fixtures/approvals';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureUsers } from '@/api/fixtures/data';
import { fixtureTransport } from '@/api/fixtures/transport';
import type { EventSourceLike } from '@/live';
import { renderApp } from '@/test/helpers';
import { pickOption } from '@/test/pick';
import { alertsLayer, fixtureControl, resetFixtureAlerts, setFixtureAlerts, wireAlerts } from './fixtureApi';
import { messages } from './messages';
import { parseAlerts } from './queries';
import css from './AlertsScreen.css?raw';

const { longWait, guardLock, unknownKind, service } = wireAlerts;

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  setFixtureUser('supervisor');
});
afterEach(() => {
  vi.useRealTimers();
  resetFixtureAlerts();
});

type Listener = (event: MessageEvent<string>) => void;
class FakeSource implements EventSourceLike {
  readonly listeners = new Map<string, Listener[]>();
  addEventListener(type: string, listener: Listener): void { this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]); }
  close(): void { return undefined; }
  emit(type: string, data: unknown = ''): void {
    const event = new MessageEvent<string>(type, { data: typeof data === 'string' ? data : JSON.stringify(data) });
    act(() => { this.listeners.get(type)?.forEach((listener) => { listener(event); }); });
  }
}
let source = new FakeSource();
const open = async () => {
  source = new FakeSource();
  renderApp('/alerts', { createSource: () => source });
  return screen.findByRole('list', { name: 'Alerts' });
};
const rows = () => within(screen.getByRole('list', { name: 'Alerts' })).getAllByRole('listitem');
const at = <T,>(list: readonly T[], i: number): T => {
  const found = list[i];
  if (found === undefined) throw new Error(`no item ${String(i)}`);
  return found;
};
const poll = () => act(async () => { await vi.advanceTimersByTimeAsync(10_000); });

describe('alerts screen', () => {
  it('shows a warning row and a locked row, each with icon and word', async () => {
    await open();
    const wait = at(rows(), 0);
    const lock = at(rows(), 1);
    expect(within(wait).getByText('Long wait').closest('.pill')?.querySelector('svg')).toBeTruthy();
    expect(within(wait).getByText(/Caller ending 6042/)).toBeTruthy();
    expect(within(wait).getByText('01:48')).toBeTruthy();
    expect(within(lock).getByText('Locked by the guard').closest('.pill')?.querySelector('svg')).toBeTruthy();
    expect(lock.className).toContain('locked');
    expect(wait.className).not.toContain('locked');
  });

  it('renders an unknown kind as a generic warning', async () => {
    setFixtureAlerts([unknownKind]);
    await open();
    expect(within(at(rows(), 0)).getByText('Needs attention')).toBeTruthy();
    expect(within(at(rows(), 0)).getByText('See the call for details')).toBeTruthy();
  });

  it('shows the empty state with a way to the wall', async () => {
    fixtureControl.scenario = 'empty';
    renderApp('/alerts');
    expect(await screen.findByText('No alerts right now')).toBeTruthy();
    const go = screen.getByRole('button', { name: 'Go to the live wall' });
    expect(document.querySelectorAll('.btn.primary')).toHaveLength(1);
    await userEvent.click(go);
    expect(window.location.pathname).toBe('/wall');
  });

  it('shows an error with its reference and keeps nothing hidden', async () => {
    fixtureControl.scenario = 'error';
    renderApp('/alerts');
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText('Alerts did not load.')).toBeTruthy();
    expect(screen.getByText(/e-7f31c2/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
  });

  it('says when alerts are not connected yet', async () => {
    fixtureControl.scenario = 'notWired';
    renderApp('/alerts');
    expect(await screen.findByText(messages.notWired.title)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Go to the live wall' })).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows the forbidden state', async () => {
    fixtureControl.scenario = 'forbidden';
    renderApp('/alerts');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.getByText(/supervisor role/)).toBeTruthy();
  });

  it('holds a new alert behind a Show button without moving rows', async () => {
    await open();
    const before = rows().map((r) => r.textContent);
    setFixtureAlerts([longWait, guardLock, unknownKind]);
    await poll();
    const show = await screen.findByRole('button', { name: /1 new alert/ });
    expect(rows().map((r) => r.textContent)).toEqual(before);
    expect(document.activeElement).not.toBe(show);
    await userEvent.click(show);
    expect(rows()).toHaveLength(3);
    expect(screen.queryByRole('button', { name: /new alert/ })).toBeNull();
  });

  it('announces a new alert once in a polite live region', async () => {
    await open();
    const region = screen.getByRole('status', { name: 'Alert updates' });
    expect(region.getAttribute('aria-live')).toBe('polite');
    expect(region.textContent).toBe('');
    setFixtureAlerts([longWait, guardLock, unknownKind]);
    await poll();
    await waitFor(() => { expect(region.textContent).toBe('New alert: Needs attention, Caller ending 3317, Loans line'); });
    await poll();
    expect(region.textContent).toBe('New alert: Needs attention, Caller ending 3317, Loans line');
  });

  it('keeps an alert the server dropped in place, marked Resolved', async () => {
    await open();
    setFixtureAlerts([guardLock]);
    await poll();
    await waitFor(() => { expect(within(at(rows(), 0)).getByText('Resolved')).toBeTruthy(); });
    expect(rows()).toHaveLength(2);
    expect(within(at(rows(), 0)).getByRole('button', { name: /Open call/ })).toBeTruthy();
  });

  it('does not mark a missing alert Resolved while the list is truncated', async () => {
    await open();
    setFixtureAlerts([guardLock], true);
    await poll();
    await waitFor(() => { expect(screen.getByText(messages.truncated)).toBeTruthy(); });
    expect(rows()).toHaveLength(2);
    expect(within(at(rows(), 0)).queryByText('Resolved')).toBeNull();
  });

  it('opens the call at /wall/:cid with a per-row label, and has no primary button', async () => {
    await open();
    expect(document.querySelectorAll('.btn.primary')).toHaveLength(0);
    await userEvent.click(screen.getByRole('button', { name: 'Open call, Caller ending 9150, Cards line' }));
    expect(window.location.pathname).toBe('/wall/c2');
  });

  it('moves between rows with arrow keys (roving tabindex)', async () => {
    await open();
    const buttons = screen.getAllByRole('button', { name: /^Open call/ });
    expect(buttons.map((b) => b.tabIndex)).toEqual([0, -1]);
    at(buttons, 0).focus();
    await userEvent.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(at(buttons, 1));
  });
});

describe('service alerts', () => {
  it('shows a service alert first with its cause, and no call to open or coach', async () => {
    setFixtureAlerts([service, longWait]);
    await open();
    const row = at(rows(), 0);
    expect(within(row).getByText('Agents not answering').closest('.pill')?.querySelector('svg')).toBeTruthy();
    expect(within(row).getByText('Service')).toBeTruthy();
    expect(within(row).getByText('New calls are not getting an agent. Check that the agent workers are running.')).toBeTruthy();
    expect(row.className).toContain('service');
    expect(within(row).queryByRole('button')).toBeNull();
    expect(within(row).queryByRole('combobox')).toBeNull();
  });

  it('names the agent version and target of a missed target, with a link to its performance tab', async () => {
    setFixtureAlerts([{ ...service, id: 'a8', kind: 'target_missed', detail_code: 'target_missed', agent: 'lost_card', version: 'v002', measure: 'tool_failure' }]);
    await open();
    const row = at(rows(), 0);
    expect(within(row).getByText('Target missed')).toBeTruthy();
    expect(within(row).getByText('lost_card v002, tool failure')).toBeTruthy();
    expect(within(row).getByRole('link', { name: 'Open performance' }).getAttribute('href')).toBe('/workflows/agent/lost_card');
  });

  it('keeps the roving tabindex on the rows that have a call', async () => {
    setFixtureAlerts([service, longWait, guardLock]);
    await open();
    const buttons = screen.getAllByRole('button', { name: /^Open call/ });
    expect(buttons.map((b) => b.tabIndex)).toEqual([0, -1]);
    at(buttons, 0).focus();
    await userEvent.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(at(buttons, 1));
  });

  it('announces a service alert in the assertive region', async () => {
    setFixtureAlerts([longWait]);
    await open();
    const urgent = screen.getByRole('status', { name: 'Urgent alerts' });
    setFixtureAlerts([longWait, service]);
    await poll();
    await waitFor(() => { expect(urgent.textContent).toBe('New alert: Agents not answering, Service'); });
    expect(screen.getByRole('status', { name: 'Alert updates' }).textContent).toBe('');
  });

  it('names every service kind and cause the server sends', () => {
    for (const kind of ['agent_unavailable', 'slow_answers', 'queue_backlog', 'observer_quiet', 'studio_bundle', 'studio_dropped', 'studio_shadowed',
      'connector_breaker', 'connector_failures', 'tools_export', 'knowledge', 'target_missed']) expect(messages.kinds[kind]).toBeTruthy();
    for (const code of ['dispatch_failing', 'agent_not_joining', 'slow_first_audio', 'queue_backed_up', 'observer_silent',
      'studio_bundle_refused', 'studio_items_dropped', 'studio_lines_shadowed',
      'connector_breaker_open', 'connector_failing', 'tools_export_stale', 'knowledge_unavailable', 'target_missed']) expect(messages.details[code]).toBeTruthy();
  });
});

it('names every observer alert kind and cause the server sends', () => {
  for (const kind of ['observer_frustrated', 'observer_weak_quality', 'observer_flag']) expect(messages.kinds[kind]).toBeTruthy();
  for (const code of ['frustrated', 'angry', 'distressed', 'weak', 'flag']) expect(messages.details[code]).toBeTruthy();
});

describe('the shadowed line alert', () => {
  const shadow = { ...service, id: 'a9', kind: 'studio_shadowed', detail_code: 'studio_lines_shadowed' };
  const link = 'Show shadowed lines';

  it('opens the shadowed lines section on the phone numbers page', async () => {
    setFixtureAlerts([shadow, service]);
    await open();
    expect(within(at(rows(), 1)).queryByRole('link')).toBeNull();
    const to = within(at(rows(), 0)).getByRole('link', { name: link });
    expect(to.getAttribute('href')).toBe('/lines#shadowed');
    await userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) }).click(to);
    const section = await screen.findByRole('group', { name: 'Shadowed studio lines' });
    await waitFor(() => { expect(document.activeElement).toBe(section); });
  });
});

describe('alerts live events and staleness', () => {
  it('asks again when an alert is raised, without waiting for the 10 s poll', async () => {
    await open();
    setFixtureAlerts([longWait, guardLock, unknownKind]);
    source.emit('alert.raised', { id: 'a3' });
    expect(await screen.findByRole('button', { name: /1 new alert/ })).toBeTruthy();
    expect(rows()).toHaveLength(2);
  });

  it('marks an alert Resolved when the server clears it', async () => {
    await open();
    setFixtureAlerts([guardLock]);
    source.emit('alert.cleared', { id: 'a1' });
    await waitFor(() => { expect(within(at(rows(), 0)).getByText('Resolved')).toBeTruthy(); });
  });

  it('ignores an alert event with a bad payload', async () => {
    await open();
    setFixtureAlerts([longWait, guardLock, unknownKind]);
    source.emit('alert.raised', { nope: 1 });
    await act(async () => { await vi.advanceTimersByTimeAsync(500); });
    expect(screen.queryByRole('button', { name: /new alert/ })).toBeNull();
  });

  it('shows a stale banner and freezes timers when the stream drops, and clears it on reconnect', async () => {
    await open();
    expect(screen.queryByText(messages.stale.title)).toBeNull();
    source.emit('error');
    expect(await screen.findByText(messages.stale.title)).toBeTruthy();
    expect(rows()).toHaveLength(2);
    source.emit('open');
    await waitFor(() => { expect(screen.queryByText(messages.stale.title)).toBeNull(); });
  });

  it('keeps the list under one stale banner with Try again when a poll fails', async () => {
    await open();
    fixtureControl.scenario = 'error';
    await poll();
    expect(await screen.findByText(messages.stale.title)).toBeTruthy();
    expect(screen.queryByText(messages.error.title)).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Try again' })).toHaveLength(1);
    expect(rows()).toHaveLength(2);
  });

  it('keeps the error reference id in the stale banner when a poll fails', async () => {
    await open();
    fixtureControl.scenario = 'error';
    await poll();
    expect(await screen.findByText(/Error ref e-7f31c2/)).toBeTruthy();
  });

  it('announces a guard lock in an assertive region and not in the polite one', async () => {
    setFixtureAlerts([longWait]);
    await open();
    const polite = screen.getByRole('status', { name: 'Alert updates' });
    const urgent = screen.getByRole('status', { name: 'Urgent alerts' });
    expect(urgent.getAttribute('aria-live')).toBe('assertive');
    setFixtureAlerts([longWait, guardLock]);
    await poll();
    await waitFor(() => { expect(urgent.textContent).toBe('New alert: Locked by the guard, Caller ending 9150, Cards line'); });
    expect(polite.textContent).toBe('');
  });

  it('announces every new alert, with the count and the first', async () => {
    setFixtureAlerts([unknownKind]);
    await open();
    const region = screen.getByRole('status', { name: 'Alert updates' });
    setFixtureAlerts([unknownKind, longWait, { ...longWait, id: 'a9' }]);
    await poll();
    await waitFor(() => { expect(region.textContent).toContain('2 new alerts'); });
  });

  it('keeps resolved rows and stale content at full contrast (no opacity)', () => {
    expect(css).not.toMatch(/opacity/);
    expect(css).toMatch(/\.alerts-row\.resolved[^}]*var\(--bg-surface\)/);
  });
});

describe('coach the assistant', () => {
  afterEach(() => { resetFixtureApprovals(); setTransport(undefined); });
  const coachOf = (row: HTMLElement) => within(row).queryByRole('combobox', { name: /Coach the assistant/ });

  it('sends the picked fixed code for the row\'s call, then refuses a second note too soon with a plain line', async () => {
    const spy = vi.fn(async (r: TransportRequest) => (await alertsLayer(r)) ?? fixtureTransport(r));
    setTransport(spy);
    setFixtureAlerts([longWait]);
    await open();
    const row = at(rows(), 0);
    const select = coachOf(row);
    expect(select).toBeTruthy();
    const u = userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) });
    if (!select) throw new Error('no coach select');
    await u.click(select); // the list mounts only while open (ui/Select)
    expect(within(await screen.findByRole('listbox')).getAllByRole('option').map((o) => o.textContent)).toEqual(['Apologise, then answer', 'Stay calm and brief', 'Check in gently']);
    await u.keyboard('{Escape}');
    await waitFor(() => { expect(screen.queryByRole('listbox')).toBeNull(); });
    await pickOption(u, select, 'calm_and_brief');
    await u.click(within(row).getByRole('button', { name: messages.coach.send }));
    expect(await within(row).findByText(messages.coach.results.sent)).toBeTruthy();
    const sent = spy.mock.calls.map(([r]) => r).filter((r) => r.method === 'POST' && r.url.endsWith('/coach')); // main's desk heartbeat also posts
    expect(sent.map((r) => [r.url, r.body])).toEqual([['/api/calls/c1/coach', JSON.stringify({ code: 'calm_and_brief' })]]);
    await u.click(within(row).getByRole('button', { name: messages.coach.send }));
    expect(await within(row).findByText(messages.coach.results.refused)).toBeTruthy();
  });

  it('is not there without calls.coach', async () => {
    const users = fixtureUsers as Record<string, Me>;
    const sup = fixtureUsers.supervisor;
    users['supervisor'] = { ...sup, permissions: sup.permissions.filter((p) => p !== 'calls.coach') };
    try {
      setFixtureAlerts([longWait]);
      await open();
      expect(coachOf(at(rows(), 0))).toBeNull();
    } finally {
      users['supervisor'] = sup;
    }
  });
});

describe('alert parser and fixtures', () => {
  it('drops a bad row, keeps an unknown kind, ignores unknown fields', () => {
    const parsed = parseAlerts({ alerts: [{ id: 'x' }, { ...unknownKind, extra: 1 }], truncated: false, server_time: 't' });
    expect(parsed.alerts.map((a) => a.id)).toEqual(['a3']);
  });

  it('keeps a service row with no call, and drops a call row missing its label', () => {
    const parsed = parseAlerts({ alerts: [service, { ...longWait, caller_label: null }], truncated: false, server_time: 't' });
    expect(parsed.alerts.map((a) => [a.id, a.call])).toEqual([['a4', null]]);
  });

  it('holds no run of 6 or more digits in any fixture string', () => {
    expect(JSON.stringify(wireAlerts)).not.toMatch(/\d{6,}/);
    expect(JSON.stringify(messages)).not.toMatch(/\d{6,}/);
  });
});

describe('queue and limit alerts', () => {
  const nobodyReady = { id: 'a5', kind: 'nobody_ready', call_id: 'c5', caller_label: 'Call ref GHJK', line: 'Cards line', queue: 'Cards', detail_code: 'everyone_not_ready', raised_at: '2026-11-14T10:05:00Z', waited_seconds: 40 };
  const abandoned = { id: 'a6', kind: 'call_abandoned', call_id: 'c6', caller_label: 'Call ref LMNP', line: 'Cards line', queue: 'Cards', detail_code: 'left_in_queue', raised_at: '2026-11-14T10:06:00Z', waited_seconds: 75 };
  const loop = { id: 'a7', kind: 'loop_limit', call_id: 'c7', caller_label: 'Call ref QRGH', line: null, agent: 'front_door', count: 2, detail_code: 'repeat_limit', raised_at: '2026-11-14T10:07:00Z', waited_seconds: null };
  const cost = { ...loop, id: 'a8', kind: 'cost_limit', agent: undefined, count: 1, detail_code: 'cost_limit' };
  const over = { ...loop, id: 'a9', kind: 'tool_over_limit', count: 3, detail_code: 'result_over_limit' };

  it('shows the queue, a plain title and a link to the call for nobody ready and an abandoned caller', async () => {
    setFixtureAlerts([nobodyReady, abandoned]);
    await open();
    const ready = at(rows(), 0);
    const gone = at(rows(), 1);
    expect(within(ready).getByText('Nobody is ready')).toBeTruthy();
    expect(within(ready).getByText('Queue Cards')).toBeTruthy();
    expect(within(ready).getByText(/everyone who is signed in is not ready/)).toBeTruthy();
    expect(within(ready).getByRole('button', { name: 'Open call, Call ref GHJK, Cards line' })).toBeTruthy();
    expect(within(gone).getByText('Caller left the queue')).toBeTruthy();
    expect(within(gone).getByText('Queue Cards')).toBeTruthy();
    expect(within(gone).getByText('01:15')).toBeTruthy();
  });

  it('shows a limit alert read from the worker trail, which has no line, with its agent and count', async () => {
    setFixtureAlerts([loop, cost, over]);
    await open();
    const [a, b, c] = [at(rows(), 0), at(rows(), 1), at(rows(), 2)];
    expect(within(a).getByText('A call hit the repeat limit')).toBeTruthy();
    expect(within(a).getByText('Agent front door')).toBeTruthy();
    expect(within(a).getByText(/\(2 times\)/)).toBeTruthy();
    expect(within(a).getByRole('button', { name: 'Open call, Call ref QRGH, unknown line' })).toBeTruthy();
    expect(within(b).getByText('A call hit its cost limit')).toBeTruthy();
    expect(within(b).getByText(/\(once\)/)).toBeTruthy();
    expect(within(c).getByText('A tool result went over its limit')).toBeTruthy();
  });

  it('keeps a call alert whose line is null instead of dropping it', () => {
    const out = parseAlerts({ alerts: [loop], truncated: false, server_time: '2026-11-14T10:08:00Z' });
    expect(out.dropped).toBe(0);
    expect(out.alerts[0]).toMatchObject({ call: { id: 'c7', line: null }, count: 2, agent: 'front_door', queue: null });
  });

  it('has a plain title and detail for every new kind and code', () => {
    ['nobody_ready', 'call_abandoned', 'loop_limit', 'cost_limit', 'tool_over_limit'].forEach((k) => { expect(messages.kinds[k]).toBeTruthy(); });
    ['everyone_not_ready', 'everyone_busy', 'nobody_signed_in', 'left_in_queue', 'repeat_limit', 'loop', 'cost_limit', 'result_over_limit'].forEach((c) => { expect(messages.details[c]).toBeTruthy(); });
  });
});
