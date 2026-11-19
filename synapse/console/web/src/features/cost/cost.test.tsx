import { screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp, renderWithProviders } from '@/test/helpers';
import { CallCostPanel } from './CallCostPanel';
import CostScreen from './CostScreen';

const role = (r: string, costUsd: number | null) => ({
  role: r, requests: 2, input: 1000, cache_read: 0, cache_creation: 0, output: 50, cost_usd: costUsd, priced: costUsd !== null, calls: 3,
});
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

  it('shows unpriced, never zero, for a model with no price', async () => {  // mutant: null rendered as 0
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
    answer({ roles: [role('voice', 0.5), role('summariser', 0.25)], total_usd: 0.75, unpriced: false });
    renderWithProviders(<CostScreen />);
    expect(await screen.findByRole('table', { name: 'Cost by role' })).toBeTruthy();
    expect(screen.getByTestId('cost-total').textContent).toContain('$0.7500');
    expect(screen.getByRole('button', { name: 'Last 7 days' }).getAttribute('aria-pressed')).toBe('true');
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
