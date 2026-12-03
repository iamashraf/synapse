import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, arrayOf, droppedOf, field, literal, nullable, num, object, rowsOf, str, type Endpoint } from '@/api';

const healthRow = object({
  day: str,
  agent: nullable(str),
  version: nullable(str),
  calls: num,
  turns: num,
  costUsd: field('cost_usd', nullable(num)),
  costCalls: field('cost_calls', num),
  budgetBreaches: field('budget_breaches', num),
  p50: field('first_audio_p50_s', nullable(num)),
  p95: field('first_audio_p95_s', nullable(num)),
  refusal: field('refusal_rate', num),
  guard: field('guard_rate', num),
  handoff: field('handoff_rate', num),
  deadline: field('deadline_rate', nullable(num)),
});
const worstTurn = object({ callId: field('call_id', str), seq: num, at: str, day: str, agent: nullable(str), version: nullable(str), firstAudio: field('first_audio_s', num) });
const fleet = object({
  days: num,
  budgetUsd: field('budget_usd', num),
  evidence: object({ calls: literal('ok', 'off', 'unavailable'), cost: literal('ok', 'off', 'unavailable'), deadlines: literal('ok', 'off', 'unreadable') }),
  rows: arrayOf(healthRow),
  worstTurns: field('worst_turns', rowsOf(worstTurn)),
  worstTurnsDropped: field('worst_turns', droppedOf(worstTurn)),
});
export type FleetHealth = ReturnType<typeof fleet>;
export type HealthRow = FleetHealth['rows'][number];
export type WorstTurn = FleetHealth['worstTurns'][number];

export const PERIODS = [1, 7, 30] as const;
export type Period = (typeof PERIODS)[number];

/** Defined here because src/api/endpoints.ts is shared. */
const fleetEndpoint = (days: Period): Endpoint<'/api/health/fleet', never, FleetHealth> => ({
  key: `health-fleet-${String(days)}`, method: 'GET', path: '/api/health/fleet', parse: fleet, search: `days=${String(days)}`,
});

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).healthLayer(r));

export const useFleetHealth = (days: Period) => useQuery(apiQuery(fleetEndpoint(days)));
