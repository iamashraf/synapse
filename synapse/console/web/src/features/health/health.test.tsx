import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp, renderWithProviders } from '@/test/helpers';
import { byVersion, summarise, windowDays } from './aggregate';
import { healthLayer } from './fixtureApi';
import HealthScreen from './HealthScreen';
import type { FleetHealth } from './queries';

const row = (o: Record<string, unknown> = {}) => ({
  day: '2026-11-13', agent: 'lost_card', version: 'v5', calls: 10, turns: 40, cost_usd: 0.5, cost_calls: 10, budget_breaches: 0,
  first_audio_p50_s: 3.9, first_audio_p95_s: 6.2, refusal_rate: 0.1, guard_rate: 0.04, handoff_rate: 0.2, deadline_rate: 0.1, ...o,
});
const turn = (o: Record<string, unknown> = {}) => ({ call_id: 'c2041', seq: 4, at: '2026-11-13T09:42:00Z', day: '2026-11-13', agent: 'lost_card', version: 'v5', first_audio_s: 9.4, ...o });
const body = (o: Record<string, unknown> = {}) => ({
  days: 7, budget_usd: 0.05, evidence: { calls: 'ok', cost: 'ok', deadlines: 'ok' }, rows: [row()], worst_turns: [turn()], ...o,
});
const answer = (b: unknown, status = 200) => { setTransport(() => Promise.resolve(new Response(JSON.stringify(b), { status, headers: { 'content-type': 'application/json' } }))); };
const stat = (label: string) => {
  const el = within(screen.getByRole('group', { name: 'Fleet summary' })).getByText(label).closest<HTMLElement>('.stat');
  if (!el) throw new Error(`no stat ${label}`);
  return el;
};

beforeEach(() => { setTransport(fixtureTransport); setFixtureUser('supervisor'); });

const vr = (o: Partial<FleetHealth['rows'][number]> = {}): FleetHealth['rows'][number] => ({
  day: '2026-11-13', agent: 'lost_card', version: 'v5', calls: 10, turns: 40, costUsd: 0.5, costCalls: 10, budgetBreaches: 0,
  p50: 3.9, p95: 6.2, refusal: 0.1, guard: 0.04, handoff: 0.2, deadline: 0.1, ...o,
});

describe('health aggregation', () => {
  it('merges days of one version: calls add, rates weight by calls, percentiles keep the worst day', () => {
    const [v] = byVersion([vr({ day: '2026-11-12', calls: 10, refusal: 0.1, p95: 5 }), vr({ day: '2026-11-13', calls: 30, refusal: 0.5, p95: 8 })]);
    expect(v?.calls).toBe(40);
    expect(v?.refusal).toBeCloseTo(0.4);
    expect(v?.p95).toBe(8);
    expect(v?.trend).toEqual([5, 8]);
  });

  it('a day the version was not live is a gap, not a zero', () => {
    const rows = [vr({ day: '2026-11-11' }), vr({ day: '2026-11-13' })];
    expect(windowDays(rows)).toEqual(['2026-11-11', '2026-11-12', '2026-11-13']);
    expect(byVersion(rows)[0]?.trend[1]).toBeNull();
    // The chosen period sets the axis length, ending on the last day with a row.
    expect(windowDays(rows, 5)).toEqual(['2026-11-09', '2026-11-10', '2026-11-11', '2026-11-12', '2026-11-13']);
    expect(windowDays(rows, 1)).toEqual(['2026-11-13']);
  });

  it('null cost stays null: no day cost means no sum, never 0', () => {
    expect(byVersion([vr({ costUsd: null })])[0]?.costUsd).toBeNull();
    const s = summarise({ days: 7, budgetUsd: 0.05, evidence: { calls: 'ok', cost: 'ok', deadlines: 'ok' }, worstTurns: [], worstTurnsDropped: 0, rows: [vr({ costUsd: null }), vr({ day: '2026-11-12', costUsd: 0.2 })] });
    expect(s.spendUsd).toBeCloseTo(0.2);
    expect(s.spendPartial).toBe(true);
  });
});

describe('health screen', () => {
  it('loaded: four stats, the version table and the worst turns, with the call linked', async () => {
    answer(body({ rows: [row(), row({ agent: 'triage', version: 'v3', calls: 5, cost_usd: 0.25 })] }));
    renderWithProviders(<HealthScreen />);
    expect(await screen.findByRole('table', { name: 'Agents and prompt versions' })).toBeTruthy();
    expect(stat('Calls').textContent).toContain('15');
    expect(stat('Spend on agent calls').textContent).toContain('$0.75');
    expect(stat('Spend on agent calls').textContent).toContain('No call over the $0.05 budget');
    expect(stat('First audio, p95').textContent).toContain('6.2');
    const worst = screen.getByRole('table', { name: 'Worst turns' });
    expect(within(worst).getByRole('link', { name: 'Open call c2041 at turn 4' }).getAttribute('href')).toBe('/wall/c2041');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('over budget: the Spend note and the row say how many calls, with an icon and words', async () => {
    answer(body({ rows: [row({ budget_breaches: 2 })] }));
    renderWithProviders(<HealthScreen />);
    await screen.findByRole('table', { name: 'Agents and prompt versions' });
    expect(stat('Spend on agent calls').textContent).toContain('2 calls over the $0.05 budget');
    expect(within(screen.getByRole('table', { name: 'Agents and prompt versions' })).getByText('2 over budget')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Cost by day' }).getAttribute('href')).toBe('/cost');
    expect(document.body.textContent).not.toMatch(/a day|daily budget/i);
  });

  it('null cost shows a dash with the reason, never $0', async () => {
    answer(body({ rows: [row({ cost_usd: null })] }));
    renderWithProviders(<HealthScreen />);
    const table = await screen.findByRole('table', { name: 'Agents and prompt versions' });
    expect(stat('Spend on agent calls').textContent).toContain('No priced call');
    expect(within(table).getByTitle('No usage line or no price for these calls').textContent).toBe('-');
    expect(document.body.textContent).not.toMatch(/\$0(\.0+)?\b(?!\.)/);
  });

  it('evidence off or down: each stat gets a quiet note and no number', async () => {
    answer(body({ evidence: { calls: 'unavailable', cost: 'off', deadlines: 'unreadable' } }));
    renderWithProviders(<HealthScreen />);
    await screen.findByRole('group', { name: 'Fleet summary' });
    expect(stat('Calls').textContent).toContain('Call history is not reachable');
    expect(stat('Spend on agent calls').textContent).toContain('Cost tracking is off');
    expect(stat('Missed deadlines').textContent).toContain('The deadline log could not be read');
    expect(stat('First audio, p95').textContent).toContain('Call history is not reachable');
    expect(within(screen.getByRole('group', { name: 'Fleet summary' })).getAllByRole('img', { name: /not available/ })).toHaveLength(4);
  });

  it('counts missed deadlines from the per-day shares', async () => {
    answer(body({ rows: [row({ calls: 20, deadline_rate: 0.25 })] }));
    renderWithProviders(<HealthScreen />);
    await screen.findByRole('group', { name: 'Fleet summary' });
    expect(stat('Missed deadlines').textContent).toContain('5');
    expect(stat('Missed deadlines').textContent).toContain('25% of calls');
  });

  it('empty: one panel says no calls yet and the period control stays', async () => {
    answer(body({ rows: [], worst_turns: [] }));
    renderWithProviders(<HealthScreen />);
    expect(await screen.findByText('No calls yet', { selector: 'strong' })).toBeTruthy();
    expect(screen.queryByRole('group', { name: 'Fleet summary' })).toBeNull();
    expect(screen.getByRole('group', { name: 'Period' })).toBeTruthy();
  });

  it('loading names itself, then error offers Try again with the reference', async () => {
    answer({ error: { code: 'unavailable', message: 'x', ref: 'e-9' } }, 503);
    renderWithProviders(<HealthScreen />);
    expect(screen.getAllByRole('status', { name: 'Loading health' }).length).toBeGreaterThan(0);
    expect(await screen.findByText('Error ref e-9')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
  });

  it('forbidden shows the existing not-available state', async () => {
    answer({ error: { code: 'forbidden', message: 'x' } }, 403);
    renderWithProviders(<HealthScreen />);
    expect(await screen.findByText(/Health is for supervisors/)).toBeTruthy();
  });

  it('the period switch asks for that window', async () => {
    const seen: string[] = [];
    setTransport(async (r) => { seen.push(r.url); return (await healthLayer(r)) ?? fixtureTransport(r); });
    renderWithProviders(<HealthScreen />);
    await screen.findByRole('table', { name: 'Worst turns' });
    await userEvent.click(screen.getByRole('button', { name: 'Last day' }));
    expect(await screen.findByText('No calls yet', { selector: 'strong' })).toBeTruthy();
    expect(seen.some((u) => u.includes('days=1'))).toBe(true);
  });

  it('keeps the columns the narrow layout hides where the stylesheet expects them (2nd and 9th)', async () => {
    answer(body());
    renderWithProviders(<HealthScreen />);
    const heads = within(await screen.findByRole('table', { name: 'Agents and prompt versions' })).getAllByRole('columnheader').map((h) => h.textContent);
    expect([heads[1], heads[8]]).toEqual(['Calls', 'p95 by day']);
  });

  it('the sparkline is an image that says its last value and its scale', async () => {
    answer(body());
    renderWithProviders(<HealthScreen />);
    expect(await screen.findByRole('img', { name: 'p95 by day, last 6.2 s, scale 0 to 10 s' })).toBeTruthy();
  });
});

describe('health route', () => {
  it('a supervisor reaches /health from the nav; an admin gets the not-available page', async () => {
    setTransport(async (r) => (await healthLayer(r)) ?? fixtureTransport(r));
    const { unmount } = renderApp('/health');
    expect(await screen.findByRole('heading', { level: 1, name: 'Health' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Health' })).toBeTruthy();
    unmount();
    setFixtureUser('admin');
    renderApp('/health');
    expect(await screen.findByText(/page needs a supervisor/)).toBeTruthy();
    expect(screen.queryByRole('link', { name: 'Health' })).toBeNull();
  }, 20000);
});
