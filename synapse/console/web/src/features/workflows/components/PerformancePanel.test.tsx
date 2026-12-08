import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { renderWithProviders } from '@/test/helpers';
import { PerformancePanel } from './PerformancePanel';

let allowed = true;
vi.mock('@/auth', async (real) => ({ ...(await real<typeof import('@/auth')>()), useCan: () => () => allowed }));
const json = (status: number, body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));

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

  it('asks for a proposal from the server-side findings and shows what was sent, or why nothing was', async () => {
    const sent: string[] = [];
    let reply = () => json(202, { agent: 'lost_card', state: 'queued', findings: 3 });
    setTransport((req) => {
      if (req.url.includes('/propose')) { sent.push(`${req.method} ${req.url} ${req.body ?? ''}`); return reply(); }
      return json(200, answer);
    });
    const user = userEvent.setup();
    renderWithProviders(<PerformancePanel name="lost_card" />);
    await user.click(await screen.findByRole('button', { name: 'Propose improvement' }));
    expect(await screen.findByText(/Sent 3 findings/)).toBeTruthy();
    expect(sent).toEqual(['POST /api/studio/agents/lost_card/propose ']);  // no findings travel from the browser
    reply = () => json(409, { error: { code: 'nothing_to_improve', message: 'x', ref: 'R1', details: { refusal: 'nothing_to_improve' } } });
    await user.click(screen.getByRole('button', { name: 'Propose improvement' }));
    expect(await screen.findByText(/Nothing to improve yet/)).toBeTruthy();
  });

  it('shows no button to someone who cannot build', async () => {
    allowed = false;
    setTransport(() => json(200, answer));
    renderWithProviders(<PerformancePanel name="lost_card" />);
    await screen.findByRole('table', { name: 'Performance' });
    expect(screen.queryByRole('button', { name: 'Propose improvement' })).toBeNull();
    allowed = true;
  });
});
