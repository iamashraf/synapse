import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, arrayOf, bool, literal, nullable, num, object, str, type Endpoint } from '@/api';
import { field } from '@/api/validate';

/** The roles the ledger labels. The server drops any other label, so the screen never shows a name it did not expect. */
export const COST_ROLES = ['voice', 'summariser', 'observer', 'supervisor', 'eval.judge', 'builder'] as const;

const roleCost = object({
  role: literal(...COST_ROLES),
  requests: num,
  input: num,
  cacheRead: field('cache_read', num),
  cacheCreation: field('cache_creation', num),
  output: num,
  costUsd: field('cost_usd', nullable(num)),
  priced: bool,
  calls: num,
  hitRate: field('hit_rate', num),
});
export type RoleCost = ReturnType<typeof roleCost>;

const dayCost = object({ day: str, totalUsd: field('total_usd', nullable(num)), unpriced: bool });
export type DayCost = ReturnType<typeof dayCost>;
const report = object({ roles: arrayOf(roleCost), totalUsd: field('total_usd', nullable(num)), unpriced: bool, byDay: field('by_day', arrayOf(dayCost)) });
const callCost = object({ callId: field('call_id', str), roles: arrayOf(roleCost), totalUsd: field('total_usd', nullable(num)), unpriced: bool });
export type CostReport = ReturnType<typeof report>;

/** Defined here because src/api/endpoints.ts is shared. */
export const callCostEndpoint: Endpoint<'/api/calls/{id}/cost', never, ReturnType<typeof callCost>> = {
  key: 'callCost', method: 'GET', path: '/api/calls/{id}/cost', parse: callCost,
};
export const PERIODS = [1, 7, 30] as const;
export type Period = (typeof PERIODS)[number];
const overview = (days: Period): Endpoint<'/api/cost', never, CostReport> => ({
  key: `cost-${String(days)}`, method: 'GET', path: '/api/cost', parse: report, search: `days=${String(days)}`,
});

export const useCallCost = (id: string) => useQuery(apiQuery(callCostEndpoint, { params: { id } }));
export const useCostOverview = (days: Period) => useQuery(apiQuery(overview(days)));

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).costLayer(r));
