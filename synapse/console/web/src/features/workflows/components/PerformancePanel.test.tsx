import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setTransport } from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { PerformancePanel } from './PerformancePanel';

const row = (id: string, kind: string, value: number | null, extra = {}) => ({ id, kind, value, target: null, blocks: false, missed: false, min_calls: 20, enough: true, ...extra });
const answer = {
  agent: 'lost_card', live: 'v002', window_days: 7, min_calls: 20, judge: { agree: 3, n: 4 },
  versions: [{
    version: 'v002', calls: 25, enough: true, cost_per_success_usd: 0.0123,
    measures: [row('task_success', 'judged', 0.8), row('latency_p95', 'latency', 4.2, { target: 3.5, blocks: true, missed: true, min_calls: 5 })],
  }],
};

describe('the performance panel', () => {
  it('shows each measure per version, the miss, the cost per successful call and the judge agreement', async () => {
    setTransport(() => Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { 'Content-Type': 'application/json' } })));
    renderWithProviders(<PerformancePanel name="lost_card" />);
    const table = await screen.findByRole('table', { name: 'Performance' });
    expect(within(table).getByText('Missed')).toBeTruthy();
    expect(within(table).getByText('80%')).toBeTruthy();
    expect(within(table).getByText('from 5 calls')).toBeTruthy();
    expect(screen.getByText(/\$0\.0123/)).toBeTruthy();
    expect(screen.getByText('The reviewer agreed with staff on 3 of 4 scored calls.')).toBeTruthy();
  });
});
