import { useQuery } from '@tanstack/react-query';
import { apiQuery, arrayOf, bool, field, literal, nullable, num, object, optional, str, type Endpoint } from '@/api';
import { turnTiming } from './turnsQueries';

const decision = object({
  at: nullable(str),
  action: str,
  outcome: nullable(str),
  reason: nullable(str),
  rules: arrayOf(str),
  step: nullable(str),
  policySha256: field('policy_sha256', nullable(str)),
});
const prompt = object({ agent: nullable(str), version: nullable(str), sha256: nullable(str), flow: nullable(str) });
const source = object({ document: str, headingPath: field('heading_path', str), effectiveDate: field('effective_date', nullable(str)) });
const verdict = literal('pass', 'fail', 'not_run');
const checks = object({ citation: verdict, figures: verdict, advice: verdict, currency: verdict });
const grounding = object({ status: literal('answered', 'refused_below_floor'), gateScore: field('gate_score', nullable(num)), sources: arrayOf(source), checks: nullable(checks) });
const step = object({ step: nullable(str), event: nullable(str), at: nullable(str) });
/** A row of the agent worker's audit trail: a tool outcome, a turn fault, a context compaction or a LangGraph fault. */
const workerEvent = object({
  at: nullable(str),
  action: str,
  outcome: literal('success', 'refused', 'error'),
  reason: nullable(str),
  tool: nullable(str),
});
const turn = object({
  seq: nullable(num),
  at: nullable(str),
  prompt: nullable(prompt),
  steps: arrayOf(step),
  decisions: arrayOf(decision),
  worker: arrayOf(workerEvent),
  line: optional(str), // the fixed line code said as this reply, by name; absent: the model's own words
  grounding: nullable(grounding),
  timing: nullable(turnTiming),
});
const roleCost = object({ role: str, costUsd: field('cost_usd', nullable(num)), priced: bool });
const callExplain = object({
  callId: field('call_id', str),
  turns: arrayOf(turn),
  decisions: literal('ok', 'truncated', 'unavailable'),
  worker: literal('ok', 'truncated', 'unavailable', 'off'),
  engine: optional(literal('direct', 'langgraph')),
  memory: nullable(object({ facts: num, openItems: field('open_items', num) })),
  cost: nullable(object({ roles: arrayOf(roleCost), totalUsd: field('total_usd', nullable(num)), unpriced: bool })),
});
export type CallExplain = ReturnType<typeof callExplain>;
export type ExplainTurn = CallExplain['turns'][number];
export type Decision = ExplainTurn['decisions'][number];
export type WorkerEvent = ExplainTurn['worker'][number];

/** Defined here because src/api/endpoints.ts is shared. */
export const callExplainEndpoint: Endpoint<'/api/calls/{id}/explain', never, CallExplain> = {
  key: 'callExplain', method: 'GET', path: '/api/calls/{id}/explain', parse: callExplain,
};

/** As the turns panel: a live call refetches every 30 s (the first load of a session writes one audit row), an ended call is read once. */
export const useCallExplain = (id: string, live: boolean) =>
  useQuery({ ...apiQuery(callExplainEndpoint, { params: { id } }), refetchInterval: live ? 30000 : false });
