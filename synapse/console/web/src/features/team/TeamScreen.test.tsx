import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { setFixtureUser } from '@/api/fixtures/control';
import type { EventSourceLike } from '@/live';
import { renderApp } from '@/test/helpers';
import { fixtureControl, resetTeamFixture, teamWire } from './fixtureApi';
import { pollControl } from './queries';
import { teamTestIds } from './testIds';
import css from './TeamScreen.css?raw';

const open = async () => {
  renderApp('/team');
  await screen.findByRole('heading', { name: 'Team', level: 1 });
};
const at = <T,>(list: readonly T[], i: number): T => {
  const found = list[i];
  if (found === undefined) throw new Error(`no item ${String(i)}`);
  return found;
};
const strip = () => screen.getByRole('list', { name: 'Agents by status' });
const tile = (name: string) => {
  const el = screen.getAllByTestId(teamTestIds.tile).find((t) => t.getAttribute('data-measure') === name);
  if (!el) throw new Error(`no tile ${name}`);
  return el;
};
/** Wire payload with metrics replaced. */
const withMetrics = (hour: Record<string, unknown> | null, today: Record<string, unknown> | null) => {
  const wire = teamWire();
  const base = wire.metrics;
  return { ...wire, metrics: { hour: hour && { ...base.hour, ...hour }, today: today && { ...base.today, ...today } } };
};
const nulls = { service_level: null, asa_seconds: null, handle_seconds: null, escalation_rate: null, containment_rate: null, returned_to_ai: null, consults: null };

beforeEach(() => { setFixtureUser('supervisor'); });
afterEach(() => { resetTeamFixture(); pollControl.ms = 10_000; });

describe('team screen: summary and agents', () => {
  it('counts every state, including a real zero, and the counts sum to the members', async () => {
    const wire = teamWire();
    fixtureControl.payload = { ...wire, members: wire.members.filter((m) => m.presence !== 'ready') };
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    expect(within(strip()).getByText('Ready').closest('li')?.textContent).toContain('0');
    expect(within(strip()).getByText('On a call').closest('li')?.textContent).toContain('3');
    const total = within(strip()).getAllByRole('listitem').reduce((sum, li) => sum + Number(li.querySelector('.stat-v')?.textContent), 0);
    expect(total).toBe(wire.members.length - 2);
    expect(screen.getByRole('status', { name: 'Team summary' }).textContent).toContain('Ready 0');
  });

  it('shows agents grouped by state with time in state and an Open call link', async () => {
    await open();
    const rows = await screen.findAllByTestId(teamTestIds.agent);
    expect(rows.map((r) => r.getAttribute('data-name')).slice(0, 4)).toEqual(['Sam', 'Lee', 'Joy', 'Raj']);
    expect(within(at(rows, 0)).getByText('4 min')).toBeTruthy();
    expect(within(at(rows, 0)).getByRole('link', { name: 'Open call for Sam' }).getAttribute('href')).toBe('/wall/c_8f2a');
    expect(within(at(rows, 3)).queryByRole('link')).toBeNull();
  });

  it('opens the call on Enter and moves between rows with arrows', async () => {
    const user = userEvent.setup();
    await open();
    const rows = await screen.findAllByTestId(teamTestIds.agent);
    at(rows, 0).focus();
    await user.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(rows[1]);
    await user.keyboard('{Enter}');
    await waitFor(() => { expect(window.location.pathname).toBe('/wall/c_91b0'); });
  });

  it('empty: nobody signed in, strip zero, queues and metrics still render', async () => {
    fixtureControl.scenario = 'empty';
    await open();
    expect(await screen.findByText('No agents are signed in.')).toBeTruthy();
    expect(within(strip()).getByText('Offline').closest('li')?.textContent).toContain('0');
    expect(screen.getByText('General')).toBeTruthy();
    expect(tile('service_level')).toBeTruthy();
  });
});

describe('team screen: queues', () => {
  it('shows target and Over target only past the target', async () => {
    await open();
    const rows = await screen.findAllByTestId(teamTestIds.queue);
    expect(within(at(rows, 0)).getByText('Target 00:30')).toBeTruthy();
    expect(within(at(rows, 0)).getByText('Over target')).toBeTruthy();
    expect(within(at(rows, 1)).getByText('Within target').closest('.pill')?.classList.contains('tone-verified')).toBe(true);
    expect(within(at(rows, 1)).queryByText('Over target')).toBeNull();
    expect(within(at(rows, 2)).getByText('No one waiting')).toBeTruthy();
    expect(screen.getByRole('table', { name: 'Queues' })).toBeTruthy();
  });
});

describe('team screen: metrics', () => {
  it('Today shows every tile with its window label', async () => {
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    expect(tile('service_level').textContent).toContain('88%');
    expect(tile('handle_seconds').textContent).toContain('04:10');
    expect(tile('consults').textContent).toContain('5');
    expect(tile('consults').textContent).toContain('Answered 80%');
    expect(tile('service_level').textContent).toContain('Today');
  });

  it('Hour toggle is client-side, shows Today only tiles from today, and does not refetch', async () => {
    const user = userEvent.setup();
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    const before = fixtureControl.calls;
    await user.click(screen.getByRole('button', { name: 'Hour' }));
    expect(tile('service_level').textContent).toContain('86%');
    expect(tile('service_level').textContent).toContain('Last hour');
    expect(tile('handle_seconds').textContent).toContain('Today only: 04:10');
    expect(tile('escalation_rate').textContent).toContain('Today only: 14%');
    expect(tile('consults').textContent).toContain('Today only: 5');
    await user.click(screen.getByRole('button', { name: 'Today' }));
    expect(tile('service_level').textContent).toContain('88%');
    expect(fixtureControl.calls).toBe(before);
  });

  it('renders the windows call-state computes: rates and consults it does not count read as no data', async () => {
    const counted = { ...nulls, service_level: 1 / 3, asa_seconds: 20 };
    fixtureControl.payload = { ...teamWire(), metrics: { hour: counted, today: { ...counted, handle_seconds: 200, returned_to_ai: 1 } } };
    const user = userEvent.setup();
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    expect(tile('service_level').textContent).toContain('33%');
    expect(tile('handle_seconds').textContent).toContain('03:20');
    expect(tile('returned_to_ai').textContent).toContain('1');
    expect(tile('escalation_rate').textContent).toContain('No ended-call count yet');
    await user.click(screen.getByRole('button', { name: 'Hour' }));
    expect(tile('asa_seconds').textContent).toContain('00:20');
    expect(tile('handle_seconds').textContent).toContain('Today only: 03:20');
  });

  it('a null metric shows a dash with a reason and an accessible name, never 0', async () => {
    fixtureControl.payload = withMetrics(nulls, nulls);
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    for (const [measure, label] of [
      ['service_level', 'Service level'], ['asa_seconds', 'Average speed of answer'], ['handle_seconds', 'Handle time'],
      ['escalation_rate', 'Escalation rate'], ['containment_rate', 'Containment rate'], ['returned_to_ai', 'Returned to AI'], ['consults', 'Consults'],
    ] as const) {
      const t = tile(measure);
      expect(within(t).getByLabelText(`${label}, no data yet`).textContent).toBe('-');
      expect(t.textContent).not.toMatch(/\b0\b|0%/);
      expect(t.textContent).toMatch(/No .* yet/);
    }
  });

  it('a null hour window or a null today window renders dashes and the rest of the screen stays', async () => {
    const user = userEvent.setup();
    fixtureControl.payload = withMetrics(null, null);
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    expect(within(tile('service_level')).getByLabelText('Service level, no data yet')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Hour' }));
    expect(within(tile('handle_seconds')).getByLabelText('Handle time, no data yet')).toBeTruthy();
    expect(screen.getByText('Sam')).toBeTruthy();
  });

  it('a 0% service level with nothing answered says why', async () => {
    fixtureControl.payload = withMetrics({}, { service_level: 0, asa_seconds: null });
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    expect(tile('service_level').textContent).toContain('0%');
    expect(tile('service_level').textContent).toContain('No offered call was answered');
  });

  it('a real zero shows 0, not a dash', async () => {
    fixtureControl.payload = withMetrics({}, { escalation_rate: 0, returned_to_ai: 0, consults: { count: 0, answer_rate: null, median_seconds: null } });
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    expect(tile('escalation_rate').textContent).toContain('0%');
    expect(tile('returned_to_ai').textContent).toMatch(/(^|[^\d])0(?!%)/);
    expect(within(tile('returned_to_ai')).queryByLabelText(/no data yet/)).toBeNull();
    expect(within(tile('consults')).queryByLabelText(/no data yet/)).toBeNull();
  });

  it('a missing metrics key rejects the whole payload as an error', async () => {
    const { metrics: _metrics, ...rest } = teamWire();
    fixtureControl.payload = rest;
    await open();
    expect(await screen.findByText('We could not load the team.')).toBeTruthy();
  });

  it('an unknown presence drops that member only', async () => {
    const wire = teamWire();
    fixtureControl.payload = { ...wire, members: [...wire.members, { id: 'u_x', name: 'Zed', presence: 'on_fire', since: wire.server_time, call_id: null }] };
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    expect(screen.queryByText('Zed')).toBeNull();
    expect(screen.getByText('Sam')).toBeTruthy();
    expect(screen.getByText('1 entry could not be shown.')).toBeTruthy();
  });
});

describe('team screen: states', () => {
  it('error: ErrorState with the ref', async () => {
    fixtureControl.scenario = 'error';
    await open();
    expect(await screen.findByText('We could not load the team.')).toBeTruthy();
    expect(screen.getByText('Error ref e-7f31c2')).toBeTruthy();
  });

  it('not wired: says not connected yet, no retry button', async () => {
    fixtureControl.scenario = 'notWired';
    await open();
    expect(await screen.findByText('The team view is not connected to the server yet.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
  });

  it('forbidden: names the supervisor role', async () => {
    fixtureControl.scenario = 'forbidden';
    await open();
    expect(await screen.findByText(/needs the supervisor role/)).toBeTruthy();
  });

  it('loading shows a skeleton, not data', async () => {
    fixtureControl.scenario = 'slow';
    await open();
    expect(screen.getByRole('status', { name: 'Loading the team' })).toBeTruthy();
    expect(screen.queryByText('Sam')).toBeNull();
  });

  it('a failed refresh keeps the last good data with a Stale pill', async () => {
    pollControl.ms = 40;
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    fixtureControl.scenario = 'error';
    expect(await screen.findByTestId(teamTestIds.stale)).toBeTruthy();
    expect(screen.getByText('Stale')).toBeTruthy();
    expect(screen.getByText('Sam')).toBeTruthy();
    expect(screen.getByText('We could not load the team.')).toBeTruthy();
  });
});

type Listener = (event: MessageEvent<string>) => void;
class FakeSource implements EventSourceLike {
  readonly listeners = new Map<string, Listener[]>();
  addEventListener(type: string, listener: Listener): void { this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]); }
  close(): void { return undefined; }
  emit(type: string, data: unknown): void {
    const event = new MessageEvent<string>(type, { data: JSON.stringify(data) });
    act(() => { this.listeners.get(type)?.forEach((listener) => { listener(event); }); });
  }
}

describe('team live events', () => {
  const openLive = async () => {
    const source = new FakeSource();
    renderApp('/team', { createSource: () => source });
    await screen.findAllByTestId(teamTestIds.agent);
    return source;
  };
  const stateOf = (name: string) => screen.getAllByTestId(teamTestIds.agent).find((r) => r.getAttribute('data-name') === name)?.textContent ?? '';

  it('moves an agent to the new state on a presence event, without a refetch', async () => {
    const source = await openLive();
    const calls = fixtureControl.calls;
    expect(stateOf('Ana')).toContain('Ready');
    source.emit('presence', { userId: 'u_ana', presence: 'not_ready' });
    await waitFor(() => { expect(stateOf('Ana')).toContain('Not ready'); });
    expect(within(strip()).getByText('Ready').closest('li')?.textContent).toContain('1');
    expect(fixtureControl.calls).toBe(calls);
  });

  it('ignores a presence event for someone not on the team', async () => {
    const source = await openLive();
    source.emit('presence', { userId: 'u_nobody', presence: 'offline' });
    expect(within(strip()).getByText('Offline').closest('li')?.textContent).toContain('4');
  });

  it('updates a queue count on queue.counts and clears the oldest wait at zero', async () => {
    const source = await openLive();
    source.emit('queue.counts', { queue: 'general', waiting: 0 });
    const row = await screen.findByRole('row', { name: /General/ });
    await waitFor(() => { expect(within(row).getByText('0')).toBeTruthy(); });
    expect(within(row).queryByText('Over target')).toBeNull();
  });
});

describe('team fixtures', () => {
  it('hold no run of 6 or more digits', () => {
    expect(JSON.stringify(teamWire())).not.toMatch(/\d{6,}/);
  });
});

describe('team stale styling', () => {
  it('keeps stale content at full contrast: no opacity, a sunken surface instead', () => {
    expect(css).not.toMatch(/opacity/);
    expect(css).toMatch(/\.team-dim[^{]*\{[^}]*var\(--bg-sunken\)/);
  });
  it('uses the shared presence tone for on call', async () => {
    await open();
    await screen.findAllByTestId(teamTestIds.agent);
    expect(within(strip()).getByText('On a call').closest('.pill')?.className).toContain('tone-human');
  });
});

it('stacks the strip, tiles and panels in one gapped body, fresh or stale', async () => {
  await open();
  await screen.findAllByTestId(teamTestIds.agent);
  expect(strip().closest('.team-body')).toBeTruthy();
});
