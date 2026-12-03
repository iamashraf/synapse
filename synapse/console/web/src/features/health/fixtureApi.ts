import { ApiError } from '@/api/errors';
import { fixtureDays } from '@/api/fixtures/costReport';
import { routeLayer } from '@/api/fixtures/layer';

const BUDGET = 0.05;
const p95Days = [6.1, 6.4, 6.0, 6.9, 6.3, 7.2, 6.8];

// agent, version, calls a day, cost a day, p50, p95 offset, refusal, guard, hand-off, deadline, first live day index
const versions = [
  ['lost_card', 'v5', 2, 1.0, 3.9, 0, 0.09, 0.04, 0.18, 0.02, 0],
  ['lost_card', 'v4', 1, 0.66, 4.4, 1.2, 0.06, 0.03, 0.17, 0.05, 0],
  ['triage', 'v3', 1, 0.5, 4.1, -0.3, 0.03, 0.07, 0.12, 0.03, 0],
  ['knowledge', 'v6', 1, 0.58, 4.8, 0.4, 0.12, 0.02, 0.05, 0.04, 0],
  ['dispute', 'v2', 1, 0.17, 3.6, -1.5, 0.04, 0.01, 0.33, 0, 3],
] as const;

const worstTurns = [
  ['c2041', 4, 'lost_card', 'v5', 9.4, 0], ['c2038', 2, 'triage', 'v3', 8.1, 0], ['c2033', 5, 'lost_card', 'v4', 7.9, 1],
  ['c2029', 3, 'knowledge', 'v6', 6.6, 1], ['c2027', 6, 'lost_card', 'v4', 6.2, 2],
] as const;

/** A wire-shaped GET /api/health/fleet. 1 day has no calls, 7 days is a normal week with one call over budget, 30 days fails after a pause (the loading state is visible meanwhile). */
function fleet(days: number) {
  const window = fixtureDays(Math.min(days, 7));
  const rows = days === 1 ? [] : window.flatMap((day, di) => versions.filter((v) => v[10] <= di).map(([agent, version, calls, cost, p50, off, refusal, guard, handoff, deadline]) => ({
    day, agent, version, calls, turns: calls * 4, cost_usd: cost, cost_calls: calls,
    budget_breaches: agent === 'lost_card' && version === 'v5' && di === 5 ? 1 : 0,
    first_audio_p50_s: p50, first_audio_p95_s: Number(((p95Days[di] ?? 6) + off).toFixed(1)),
    refusal_rate: refusal, guard_rate: guard, handoff_rate: handoff, deadline_rate: deadline,
  })));
  const recent = window.slice(-3).reverse();
  const worst = days === 1 ? [] : worstTurns.map(([call_id, seq, agent, version, first_audio_s, back]) => {
    const day = recent[back] ?? '2026-11-13';
    return { call_id, seq, agent, version, first_audio_s, day, at: `${day}T1${String(seq)}:42:00Z` };
  });
  return { days, budget_usd: BUDGET, evidence: { calls: 'ok', cost: 'ok', deadlines: 'ok' }, rows, worst_turns: worst };
}

export const healthLayer = routeLayer([
  {
    method: 'GET', path: /^\/api\/health\/fleet$/,
    make: async (r) => {
      const days = Number(/days=(\d+)/.exec(r.url)?.[1] ?? 7);
      if (days >= 30) {
        await new Promise((done) => setTimeout(done, 1500));
        throw new ApiError('http', 'Fixture error.', 503, 'unavailable', 'e-7f31c2');
      }
      return fleet(days);
    },
  },
]);
