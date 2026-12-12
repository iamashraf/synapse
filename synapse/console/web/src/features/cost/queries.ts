import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, arrayOf, bool, nullable, num, object, str, type Endpoint } from '@/api';
import { field } from '@/api/validate';

const roleCost = object({
  role: str, // open: the server keeps any well-formed label, and a new role must not blank the page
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

if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).costLayer(r));
