/**
 * Fixture mode for the insights reads: wire-shaped answers that follow synapse/console/prompts_api.py (insights_sync) and
 * answers_api.py (knowledge_misses), including the rule that question text goes only to a holder of answer.read.
 * Fake by construction: invented counts and questions.
 */
import type { FixtureLayer, TransportRequest } from '@/api';
import { getFixtureUser } from '@/api/fixtures/control';
import { fixtureUsers } from '@/api/fixtures/data';

export type InsightsScenario = 'ok' | 'error';
/** Tests set this; `?insights=error` picks it on load. */
export const insightsFixture: { scenario: InsightsScenario; calls: string[] } = {
  scenario: new URLSearchParams(window.location.search).get('insights') === 'error' ? 'error' : 'ok', calls: [],
};

const can = (permission: string) => fixtureUsers[getFixtureUser()].permissions.includes(permission);
const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const failure = (status: number, code: string) => reply(status, { error: { code, message: 'Fixture refusal.', ref: 'e-fixture' } });

const AGENTS = [
  { agent: 'front_door', active: 'v007', running: 'v006', pending_rollout: true, candidates: 1, feedback: { total: 2, improve: 1 }, attention: ['candidate_waiting', 'pending_rollout', 'improve_flagged'] },
  { agent: 'lost_card', active: 'v007', running: 'v007', pending_rollout: false, candidates: 1, feedback: { total: 0, improve: 0 }, attention: ['candidate_waiting'] },
  { agent: 'citation_guard', active: 'v001', running: 'v001', pending_rollout: false, candidates: 0, feedback: { total: 0, improve: 0 }, attention: [] },
];
const ROWS = [
  { answer_id: 'a'.repeat(32), agent: 'products_loans', reason: 'not_in_corpus', sub: null, tags: ['fees'], gate_score: 0.21, created_at: '2026-11-28T10:00:00Z', question: 'what is the swift fee', repeats: 2 },
  { answer_id: 'b'.repeat(32), agent: 'products_loans', reason: 'failed_check', sub: 'figures', tags: ['cards'], gate_score: 0.64, created_at: '2026-11-27T15:20:00Z', question: 'what is the card limit', repeats: 1 },
];

/** Answers /api/insights/*; anything else falls through. */
export const insightsLayer: FixtureLayer = (r) => Promise.resolve(answer(r));

function answer(r: TransportRequest): Response | undefined {
  const [path = '', search = ''] = r.url.split('?');
  if (r.method !== 'GET' || !path.startsWith('/api/insights/')) return undefined;
  insightsFixture.calls.push(r.url);
  if (!can('insights.read')) return failure(403, 'forbidden');
  if (insightsFixture.scenario === 'error') return failure(503, 'dependency_down');
  if (path === '/api/insights/agents') return reply(200, { agents: AGENTS, evidence: 'ok', window: 'recent' });
  if (path !== '/api/insights/knowledge-misses') return undefined;
  const agent = new URLSearchParams(search).get('agent');
  const rows = ROWS.filter((x) => agent === null || x.agent === agent).map((x) => ({ ...x, question: can('answer.read') ? x.question : null }));
  return reply(200, rows.length === 0
    ? { days: 14, total: 0, by_reason: {}, by_tag: {}, rows }
    : { days: 14, total: 3, by_reason: { not_in_corpus: 2, failed_check: 1 }, by_tag: { fees: 2, cards: 1 }, rows });
}
