import { screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp, renderWithProviders } from '@/test/helpers';
import { CallCostPanel } from './CallCostPanel';
import CostScreen from './CostScreen';

const role = (r: string, costUsd: number | null) => ({
  role: r, requests: 2, input: 1000, cache_read: 0, cache_creation: 0, output: 50, cost_usd: costUsd, priced: costUsd !== null, calls: 3, hit_rate: 0,
});
const day = (d: string, total: number | null) => ({ day: d, roles: [], total_usd: total, unpriced: total === null });
const answer = (body: unknown, status = 200) => { setTransport(() => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } }))); };
const code = (c: string, status: number) => ({ error: { code: c, message: 'server words', ref: 'e-1' }, status });

beforeEach(() => { setTransport(fixtureTransport); setFixtureUser('supervisor'); });

describe('call cost panel', () => {
  it('lists each role with tokens and USD and a total', async () => {
    answer({ call_id: 'a'.repeat(32), roles: [role('voice', 0.0123), role('observer', 0.001)], total_usd: 0.0133, unpriced: false });
    renderWithProviders(<CallCostPanel callId={'a'.repeat(32)} />);
    const table = await screen.findByRole('table', { name: 'Cost by role' });
    expect(within(table).getByText('voice')).toBeTruthy();
    expect(within(table).getByText('$0.0123')).toBeTruthy();
    expect(screen.getByTestId('cost-total').textContent).toContain('$0.0133');
  });

  it('shows unpriced, never zero, for a model with no price', async () => {
    answer({ call_id: 'a'.repeat(32), roles: [role('voice', null)], total_usd: null, unpriced: true });
    renderWithProviders(<CallCostPanel callId={'a'.repeat(32)} />);
    const cell = await screen.findByTestId('cost-usd');
    expect(cell.textContent).toBe('unpriced');
    expect(screen.getByTestId('cost-total').textContent).toContain('unpriced');
    expect(screen.queryByText(/\$0/)).toBeNull();
  });

  it('has loading, empty, error and forbidden states', async () => {
    answer({ call_id: 'a'.repeat(32), roles: [], total_usd: 0, unpriced: false });
    const { unmount } = renderWithProviders(<CallCostPanel callId={'a'.repeat(32)} />);
    expect(screen.getByRole('status', { name: 'Loading cost' })).toBeTruthy();
    expect(await screen.findByText('No cost recorded yet')).toBeTruthy();
    unmount();
    answer({ error: { code: 'forbidden', message: 'x' } }, 403);
    renderWithProviders(<CallCostPanel callId={'b'.repeat(32)} />);
    expect(await screen.findByText(/visible to supervisors/)).toBeTruthy();
  });
});

describe('cost overview', () => {
  it('shows per-role totals and a period switch', async () => {
    answer({ roles: [role('voice', 0.5), role('summariser', 0.25)], total_usd: 0.75, unpriced: false, by_day: [] });
    renderWithProviders(<CostScreen />);
    expect(await screen.findByRole('table', { name: 'Cost by role' })).toBeTruthy();
    expect(screen.getByTestId('cost-total').textContent).toContain('$0.75');
    expect(screen.getByRole('button', { name: 'Last 7 days' }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.queryByRole('group', { name: 'Cost per day, USD' })).toBeNull();
  });

  it('draws cost per day from $0 with a value on the highest and the latest day, and no budget line', async () => {
    answer({ roles: [role('voice', 5)], total_usd: 5, unpriced: false, by_day: [day('2026-11-11', 2), day('2026-11-12', 6), day('2026-11-13', 1.5)] });
    renderWithProviders(<CostScreen />);
    const chart = await screen.findByRole('group', { name: 'Cost per day, USD' });
    const bars = within(chart).getAllByRole('img');
    expect(bars.map((b) => b.getAttribute('aria-label'))).toEqual(['Wed 11 Nov: $2.00', 'Thu 12 Nov: $6.00', 'Fri 13 Nov: $1.50']);
    const bar = (i: number) => bars[i]?.querySelector<HTMLElement>('.cost-bar');
    expect(bar(1)?.style.height).toBe('100%');
    expect(bar(0)?.style.height).toBe(`${String((2 / 6) * 100)}%`);
    expect(within(chart).getByText('$0.00')).toBeTruthy();
    expect(chart.textContent).toContain('$6.00');
    expect(chart.textContent).toContain('$1.50');
    expect(chart.textContent).not.toMatch(/budget/i);
  });

  it('an unpriced day has no bar and says unpriced, never $0', async () => {
    answer({ roles: [role('voice', 5)], total_usd: 5, unpriced: false, by_day: [day('2026-11-12', 3), day('2026-11-13', null)] });
    renderWithProviders(<CostScreen />);
    const chart = await screen.findByRole('group', { name: 'Cost per day, USD' });
    const bars = within(chart).getAllByRole('img');
    expect(bars[1]?.getAttribute('aria-label')).toBe('Fri 13 Nov: unpriced');
    expect(bars[1]?.querySelector<HTMLElement>('.cost-bar')?.style.height).toBe('0%');
    expect(chart.textContent).toContain('unpriced');
  });

  it('the By role table carries Cache hit %, n/a where a role has no cache', async () => {
    const cached = { ...role('voice', 0.5), cache_read: 750, cache_creation: 0, hit_rate: 0.43 };
    answer({ roles: [cached, role('observer', 0.1)], total_usd: 0.6, unpriced: false, by_day: [] });
    renderWithProviders(<CostScreen />);
    const table = await screen.findByRole('table', { name: 'Cost by role' });
    const cells = (name: string) => within(within(table).getByText(name).closest('tr') as HTMLElement).getAllByRole('cell').map((c) => c.textContent);
    expect(within(table).getByRole('columnheader', { name: 'Cache hit %' })).toBeTruthy();
    expect(cells('voice')).toContain('43');
    expect(cells('observer')).toContain('n/a');
  });

  it('says not configured when the server has no cost data', async () => {
    const c = code('not_configured', 503);
    answer(c, 503);
    renderWithProviders(<CostScreen />);
    expect(await screen.findByText('Cost data is not configured on this server.')).toBeTruthy();
  });
});

describe('cost route is supervisor only', () => {
  it('a supervisor reaches /cost', async () => {
    renderApp('/cost');
    expect(await screen.findByRole('heading', { level: 1, name: 'LLM cost' })).toBeTruthy();
  });
  it('an admin does not (mutant: permission null)', async () => {
    setFixtureUser('admin');
    renderApp('/cost');
    expect(await screen.findByText(/llm cost page/i)).toBeTruthy();
    expect(screen.queryByRole('heading', { level: 1, name: 'LLM cost' })).toBeNull();
  });
});
