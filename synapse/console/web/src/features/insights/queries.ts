import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, arrayOf, bool, droppedOf, field, literal, nullable, num, object, optional, request, rowsOf, str, type Endpoint } from '@/api';
import { recordOf } from '@/api/validate';

/** Closed lists the server sends (prompts_api.insights_sync, knowledge/answerlog.py MISS_REASONS). An unknown word shows as sent. */
export const ATTENTION = ['candidate_waiting', 'pending_rollout', 'improve_flagged', 'scored_no'] as const;
export const MISS_REASONS = ['not_in_corpus', 'failed_check', 'partial', 'low_grounding', 'reviewed_incorrect'] as const;

const agentRow = object({
  agent: str, running: nullable(str), pendingRollout: field('pending_rollout', nullable(bool)), candidates: num,
  feedback: object({ total: num, improve: num }), attention: arrayOf(str),
});
const agents = object({ agents: rowsOf(agentRow), dropped: field('agents', droppedOf(agentRow)), evidence: literal('ok', 'off', 'unavailable'), window: str });
const missRow = object({
  answerId: field('answer_id', str), agent: nullable(str), reason: str, sub: nullable(str), tags: arrayOf(str),
  gateScore: field('gate_score', nullable(num)), createdAt: field('created_at', nullable(str)), question: nullable(str), repeats: num,
});
const misses = object({ days: num, total: num, byReason: field('by_reason', recordOf(num)), byTag: field('by_tag', recordOf(num)), rows: rowsOf(missRow), dropped: field('rows', droppedOf(missRow)) });

// The part of GET /api/prompts/{agent} this panel reads. Features never import each other, so the prompts page's parser is not reused.
const count = optional(num);
const promptVersion = object({
  version: str, state: str,
  evidence: nullable(object({
    calls: count, refused: count, handoffs: count, guardFlags: field('guard_flags', count), toPerson: field('to_person', count),
    scorecard: object({ scoredCalls: field('scored_calls', num), items: object({ yes: num, partly: num, no: num }) }),
  })),
  feedback: arrayOf(object({ improve: bool })),
});
const promptDetail = object({ running: nullable(str), evidence: literal('ok', 'off', 'unavailable'), versions: arrayOf(promptVersion) });

export type PromptDetail = ReturnType<typeof promptDetail>;
export type InsightAgent = ReturnType<typeof agentRow>;
export type Misses = ReturnType<typeof misses>;
export type MissRow = ReturnType<typeof missRow>;

const agentsEndpoint: Endpoint<'/api/insights/agents', never, ReturnType<typeof agents>> = { key: 'insightsAgents', method: 'GET', path: '/api/insights/agents', parse: agents };
const missesEndpoint = (agent: string | undefined): Endpoint<'/api/insights/knowledge-misses', never, Misses> =>
  ({ key: 'insightsMisses', method: 'GET', path: '/api/insights/knowledge-misses', parse: misses, ...(agent === undefined ? {} : { search: `agent=${encodeURIComponent(agent)}` }) });

const promptEndpoint: Endpoint<'/api/prompts/{agent}', never, PromptDetail> = { key: 'insightsPrompt', method: 'GET', path: '/api/prompts/{agent}', parse: promptDetail };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
// This module loads with the app shell, so the layer looks at the path before it loads the fixtures: no other request waits for them.
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (r.url.startsWith('/api/insights/') ? (await import('./fixtureApi')).insightsLayer(r) : undefined));

export const usePromptDetail = (agent: string) => useQuery(apiQuery(promptEndpoint, { params: { agent } }));
/** `enabled` is false when the role lacks insights.read, so no request goes out. */
export const useInsightAgents = (enabled: boolean) => useQuery({ ...apiQuery(agentsEndpoint), enabled });
// The agent is part of the query string, so it goes in the key too.
export const useMisses = (agent: string | undefined, enabled: boolean) => useQuery({
  queryKey: ['insightsMisses', agent ?? null],
  queryFn: ({ signal }) => request(missesEndpoint(agent), { signal }),
  enabled,
});
