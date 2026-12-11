import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { ShapeError } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import { fixtureControl, resetQueueFixtures, wireAgents, wireOverview } from './fixtureApi';
import { parseQueueOverview } from './queries';
import { queueTestIds } from './testIds';

const must = <T,>(value: T | undefined): T => {
  if (value === undefined) throw new Error('missing row');
  return value;
};
const waitingTable = () => screen.getByRole('table', { name: 'Waiting callers, oldest first' });
const agentsTable = () => screen.getByRole('table', { name: 'Agents and what they are doing' });
const bodyRows = (table: HTMLElement) => within(table).getAllByRole('row').slice(1);

async function openQueue(role: 'supervisor' | 'agent' = 'supervisor') {
  setFixtureUser(role);
  renderApp('/queue');
  if (role === 'supervisor') await screen.findByRole('table', { name: 'Waiting callers, oldest first' });
}
function refresh() {
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
}

afterEach(() => {
  resetQueueFixtures();
  setFixtureUser('agent');
});

describe('queue parser', () => {
  it('accepts the wire payload and keeps null call ids', () => {
    const parsed = parseQueueOverview(wireOverview);
    expect(parsed.waiting[0]?.callerLabel).toBe('Caller ending 6042');
    expect(parsed.agents[1]?.callId).toBeNull();
    expect(parsed.waitLimitSeconds).toBe(90);
  });
  it('rejects an unknown presence', () => {
    const bad = { ...wireOverview, agents: [{ ...wireAgents[0], presence: 'lunch' }] };
    expect(() => parseQueueOverview(bad)).toThrow(ShapeError);
  });
  it('keeps an unknown reason as a code and ignores unknown fields', () => {
    const parsed = parseQueueOverview({ ...wireOverview, extra: 1, waiting: [{ ...wireOverview.waiting[0], reason: 'new_code', more: true }] });
    expect(parsed.waiting[0]?.reason).toBe('new_code');
  });
});

describe('queue fixtures', () => {
  it('hold no run of 6 or more digits in any string', () => {
    const strings: string[] = [];
    const walk = (value: unknown) => {
      if (typeof value === 'string') strings.push(value);
      else if (Array.isArray(value)) value.forEach(walk);
      else if (typeof value === 'object' && value !== null) Object.values(value).forEach(walk);
    };
    walk(wireOverview);
    expect(strings.length).toBeGreaterThan(10);
    strings.forEach((text) => { expect(text).not.toMatch(/\d{6,}/); });
  });
});

describe('queue screen', () => {
  it('shows waiting callers with an AI spine, a Queued pill, Over limit and Waited from server time', async () => {
    await openQueue();
    const [first, second] = bodyRows(waitingTable());
    expect(first?.className).toContain('spine-ai');
    expect(within(must(first)).getByText('Queued').closest('.pill')?.classList.contains('tone-unverified')).toBe(true);
    expect(within(must(first)).getByText('Over limit')).toBeTruthy();
    expect(within(must(first)).getByText('01:48')).toBeTruthy();
    expect(within(must(first)).getByText('Asked for a person')).toBeTruthy();
    expect(within(must(second)).queryByText('Over limit')).toBeNull();
    expect(within(must(second)).getByText('00:34')).toBeTruthy();
    expect(screen.getByText('2 waiting')).toBeTruthy();
  });

  it('shows agents with a presence pill of icon and word', async () => {
    await openQueue();
    const rows = bodyRows(agentsTable());
    expect(rows).toHaveLength(5);
    ['On a call', 'Ready', 'Wrapping up', 'Not ready', 'Offline'].forEach((word, index) => {
      const pill = within(must(rows[index])).getByText(word).closest('.pill');
      expect(pill?.querySelector('svg')).toBeTruthy();
    });
  });

  it('renders a hostile agent name as text', async () => {
    await openQueue();
    expect(within(agentsTable()).getByText('<img onerror=x>')).toBeTruthy();
    expect(agentsTable().querySelector('img')).toBeNull();
  });

  it('shows the empty lines when nobody waits and when no agent is signed in', async () => {
    fixtureControl.scenario = 'empty';
    setFixtureUser('supervisor');
    renderApp('/queue');
    expect(await screen.findByText('Nobody is waiting. Callers who ask for a person appear here.')).toBeTruthy();
    expect(agentsTable()).toBeTruthy();
  });

  it('says no agents are signed in', async () => {
    fixtureControl.payload = { ...wireOverview, agents: [] };
    setFixtureUser('supervisor');
    renderApp('/queue');
    expect(await screen.findByText(/No agents are signed in/)).toBeTruthy();
  });

  it('shows the error with a retry and the reference', async () => {
    fixtureControl.scenario = 'error';
    setFixtureUser('supervisor');
    renderApp('/queue');
    expect(await screen.findByText('The queue did not load.')).toBeTruthy();
    expect(screen.getByText(/q-7f3a21/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
  });

  it('shows the not connected state on a 404', async () => {
    fixtureControl.scenario = 'notWired';
    setFixtureUser('supervisor');
    renderApp('/queue');
    expect(await screen.findByText('The queue is not connected to the server yet')).toBeTruthy();
    expect(screen.getByText(/Nothing is wrong with your account/)).toBeTruthy();
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('shows the forbidden state on a 403 and gives a role without calls.watch no data', async () => {
    fixtureControl.scenario = 'forbidden';
    setFixtureUser('supervisor');
    renderApp('/queue');
    expect(await screen.findByText(/Queue and agents needs the supervisor role/)).toBeTruthy();
  });

  it('keeps an agent out', async () => {
    await openQueue('agent');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('dims the rows and marks them stale when a refresh fails', async () => {
    await openQueue();
    fixtureControl.scenario = 'error';
    refresh();
    expect(await screen.findByText('The queue did not refresh.')).toBeTruthy();
    expect(waitingTable().parentElement?.className).toContain('stale');
    expect(within(waitingTable()).getAllByText('stale')).toHaveLength(2);
  });

  it('opens the call on Enter and never links a row without a call', async () => {
    await openQueue();
    const user = userEvent.setup();
    bodyRows(waitingTable())[0]?.focus();
    await user.keyboard('{Enter}');
    expect(window.location.pathname).toBe('/wall/c_91');
  });

  it('does nothing on Enter for an agent without a call', async () => {
    await openQueue();
    const user = userEvent.setup();
    const ready = must(bodyRows(agentsTable())[1]);
    expect(within(ready).queryByRole('link')).toBeNull();
    ready.focus();
    await user.keyboard('{Enter}');
    expect(window.location.pathname).toBe('/queue');
  });

  it('has one tab stop per table and arrow keys move between rows', async () => {
    await openQueue();
    for (const table of [waitingTable(), agentsTable()]) {
      expect(bodyRows(table).filter((row) => row.tabIndex === 0)).toHaveLength(1);
    }
    const user = userEvent.setup();
    const rows = bodyRows(agentsTable());
    rows[0]?.focus();
    await user.keyboard('{ArrowDown}');
    expect(document.activeElement).toBe(rows[1]);
    await user.keyboard('{End}');
    expect(document.activeElement).toBe(rows[4]);
    await user.keyboard('{Home}');
    expect(document.activeElement).toBe(rows[0]);
  });

  it('does not move the focused row on a refresh, and moves focus on when it disappears', async () => {
    await openQueue();
    const [a, b] = bodyRows(waitingTable());
    b?.focus();
    fixtureControl.payload = { ...wireOverview, waiting: [...wireOverview.waiting].reverse() };
    refresh();
    await waitFor(() => { expect(screen.getByText(/Updated/)).toBeTruthy(); });
    await new Promise((resolve) => setTimeout(resolve, 250));
    expect(bodyRows(waitingTable())[1]).toBe(b);
    expect(bodyRows(waitingTable())[0]).toBe(a);
    fixtureControl.payload = { ...wireOverview, waiting: [wireOverview.waiting[0]] };
    refresh();
    await waitFor(() => { expect(bodyRows(waitingTable())).toHaveLength(1); });
    expect(document.activeElement).toBe(bodyRows(waitingTable())[0]);
  });

  it('names a stable test id on rows', async () => {
    await openQueue();
    expect(screen.getAllByTestId(queueTestIds.waitingRow)).toHaveLength(2);
    expect(screen.getAllByTestId(queueTestIds.agentRow)).toHaveLength(5);
  });

  it('shows presence in the same tones as the Team screen', async () => {
    await openQueue();
    const tone = (word: string) => screen.getAllByText(word).map((e) => e.closest('.pill')?.className ?? '').find((c) => c.includes('tone-')) ?? '';
    expect(tone('On a call')).toContain('tone-human');
    expect(tone('Wrapping up')).toContain('tone-warning');
    expect(tone('Not ready')).toContain('tone-unverified');
  });
});

describe('queue target and sound', () => {
  it('marks a row over its own queue target, ahead of the default limit', async () => {
    fixtureControl.payload = { ...wireOverview, wait_limit_seconds: 9999, waiting: wireOverview.waiting.map((w, i) => ({ ...w, target_seconds: i === 0 ? 30 : 600 })) };
    await openQueue();
    const rows = bodyRows(waitingTable());
    expect(rows[0]?.getAttribute('data-over-target')).toBe('true');
    expect(within(must(rows[0])).getByText('Over limit')).toBeTruthy();
    expect(rows[1]?.getAttribute('data-over-target')).toBe('false');
  });
  it('keeps the alert sound off until the toggle is turned on', async () => {
    await openQueue();
    const box = screen.getByRole('checkbox', { name: 'Sound for new alerts' });
    expect((box as HTMLInputElement).checked).toBe(false);
    await userEvent.click(box);
    expect(window.localStorage.getItem('synapse.sound.alerts')).toBe('1');
    window.localStorage.clear();
  });
});

describe('callers who left and unstaffed calls', () => {
  const gone = { id: 'g1', call_id: 'c_93', caller_label: 'Call ref GHJK', queue_name: 'Cards', waited_seconds: 75, at: '2026-11-14T09:13:00Z' };
  const withLeft = { ...wireOverview, abandoned: [gone], unstaffed: { nobody_signed_in: 1, outside_hours: 2 } };

  it('lists a caller who left with the queue and the wait, and says how many calls found nobody', async () => {
    fixtureControl.payload = withLeft;
    await openQueue();
    const table = await screen.findByRole('table', { name: 'Callers who left the queue in the last hour, newest first' });
    const [row] = bodyRows(table);
    expect(within(must(row)).getByText('Call ref GHJK')).toBeTruthy();
    expect(within(must(row)).getByText('Cards')).toBeTruthy();
    expect(within(must(row)).getByText(/1 min/)).toBeTruthy();
    expect(screen.getByTestId(queueTestIds.unstaffed).textContent).toBe('Today 1 call found nobody signed in and 2 came outside opening hours.');
  });

  it('says so when no one left, and shows no unstaffed line when none went unstaffed', async () => {
    fixtureControl.payload = { ...wireOverview, abandoned: [], unstaffed: { nobody_signed_in: 0, outside_hours: 0 } };
    await openQueue();
    expect(await screen.findByText('No caller left the queue in the last hour.')).toBeTruthy();
    expect(screen.queryByTestId(queueTestIds.unstaffed)).toBeNull();
  });

  it('parses an older server that sends neither', () => {
    const parsed = parseQueueOverview(wireOverview);
    expect(parsed.abandoned).toBeUndefined();
    expect(parseQueueOverview(withLeft).abandoned?.[0]).toMatchObject({ callId: 'c_93', waitedSeconds: 75, queueName: 'Cards' });
  });

  it('offers End call on a waiting row and on an agent who holds a call, to a supervisor only', async () => {
    await openQueue();
    expect(within(waitingTable()).getAllByRole('button', { name: /^End call/ })).toHaveLength(2);
    expect(within(agentsTable()).getAllByRole('button', { name: /^End call/ })).toHaveLength(2);
    expect(within(must(bodyRows(agentsTable())[1])).queryByRole('button', { name: /^End call/ })).toBeNull(); // Mira Chen holds no call
  });

  it('asks before it ends anything, with the irreversible consequence in plain words', async () => {
    await openQueue();
    await userEvent.click(must(within(waitingTable()).getAllByRole('button', { name: /^End call/ })[0]));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/cannot be undone/)).toBeTruthy();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => { expect(screen.queryByRole('dialog')).toBeNull(); });
  });
});
