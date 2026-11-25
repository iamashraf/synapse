import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, arrayOf, bool, endpoints, literal, nullable, num, object, str, type Endpoint } from '@/api';
import { field } from '@/api/validate';

/** Defined here because src/api/endpoints.ts is shared. Only the fields the overview shows are parsed. */
const health = object({ ok: bool, devBanner: field('dev_banner', bool) });
const cost = object({ totalUsd: field('total_usd', nullable(num)), unpriced: (v) => v === true });
const reviews = object({ reviews: arrayOf(object({ review_state: literal('unreviewed', 'reviewed') })) });
const audit = object({
  items: arrayOf(object({ ts: nullable(str), actor: nullable(str), action: nullable(str), outcome: nullable(str) })),
  total: num,
  chain: literal('ok', 'off', 'broken', 'unreadable'),
});
export type OverviewAudit = ReturnType<typeof audit>;
export const COST_DAYS = 7;
export const AUDIT_ROWS = 5;

// /api/health is a foundation route other features may not call through `endpoints`, so the overview defines its own.
const healthEndpoint: Endpoint<'/api/health', never, ReturnType<typeof health>> = { key: 'overviewHealth', method: 'GET', path: '/api/health', parse: health };
const costEndpoint: Endpoint<'/api/cost', never, ReturnType<typeof cost>> = { key: 'overviewCost', method: 'GET', path: '/api/cost', parse: cost, search: `days=${String(COST_DAYS)}` };
const reviewsEndpoint: Endpoint<'/api/reviews', never, ReturnType<typeof reviews>> = { key: 'overviewReviews', method: 'GET', path: '/api/reviews', parse: reviews, search: 'state=unreviewed' };
const auditEndpoint: Endpoint<'/api/audit', never, OverviewAudit> = { key: 'overviewAudit', method: 'GET', path: '/api/audit', parse: audit, search: `limit=${String(AUDIT_ROWS)}&offset=0` };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).overviewLayer(r));

/** `enabled` is false when the role lacks the permission, so no request is sent for a card that is not shown. */
export const useHealth = () => useQuery(apiQuery(healthEndpoint));
export const useOverviewFlows = (enabled: boolean) => useQuery({ ...apiQuery(endpoints.flows), enabled });
export const useOverviewLines = (enabled: boolean) => useQuery({ ...apiQuery(endpoints.lines), enabled });
export const useOverviewAgents = (enabled: boolean) => useQuery({ ...apiQuery(endpoints.catalogue), enabled });
export const useOverviewCost = (enabled: boolean) => useQuery({ ...apiQuery(costEndpoint), enabled });
export const useOverviewReviews = (enabled: boolean) => useQuery({ ...apiQuery(reviewsEndpoint), enabled });
export const useOverviewAudit = (enabled: boolean) => useQuery({ ...apiQuery(auditEndpoint), enabled });
