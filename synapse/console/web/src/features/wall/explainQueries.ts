import { useQuery } from '@tanstack/react-query';
import { apiQuery, arrayOf, bool, droppedOf, field, literal, literalOr, nullable, num, object, optional, recordOf, rowsOf, str, type Endpoint, type Parser } from '@/api';
import { turnTiming } from './turnsQueries';

const decision = object({
  at: nullable(str),
  action: str,
  outcome: nullable(str),
  reason: nullable(str),
  rules: arrayOf(str),
  step: nullable(str),
  policySha256: field('policy_sha256', nullable(str)),
  rule: optional(nullable(str)), // the policy rule id that decided the act; absent from an older console
  agent: optional(nullable(str)), version: optional(nullable(str)), grant: optional(nullable(str)), tier: optional(nullable(str)),
  routeReason: field('route_reason', optional(nullable(str))), admittedBy: field('admitted_by', optional(nullable(str))),
  queue: optional(nullable(str)),
  by: optional(nullable(str)), // who acted: a sign-in name, an agent id, a rule id or a closed code
  byKind: field('by_kind', optional(nullable(str))), // person, agent, rule, code, caller or clock
  turn: optional(nullable(num)),
});
const prompt = object({
  agent: nullable(str), version: nullable(str), sha256: nullable(str), flow: nullable(str),
  // who released this version from the console and who approved a two-person release; absent for viewers without prompts.read
  releasedBy: field('released_by', optional(nullable(str))), releasedAt: field('released_at', optional(nullable(str))),
  approvedBy: field('approved_by', optional(nullable(str))),
  releasedHow: field('released_how', optional(nullable(literal('console', 'gate', 'seed')))),
});
const source = object({ document: str, headingPath: field('heading_path', str), effectiveDate: field('effective_date', nullable(str)) });
const verdict = literal('pass', 'fail', 'not_run');
const checks = object({ citation: verdict, figures: verdict, advice: verdict, currency: verdict });
const grounding = object({ status: literalOr('unknown', 'answered', 'refused_below_floor', 'uncited', 'model_error'), gateScore: field('gate_score', nullable(num)), sources: arrayOf(source), checks: nullable(checks) });
const step = object({ step: nullable(str), event: nullable(str), at: nullable(str) });
/** A row of the agent worker's audit trail: a tool outcome, a turn fault, a context compaction or a LangGraph fault. */
const workerEvent = object({
  at: nullable(str),
  action: str,
  outcome: literal('success', 'refused', 'error'),
  reason: nullable(str),
  tool: nullable(str),
  by: optional(nullable(str)), byKind: field('by_kind', optional(nullable(str))),
});
const observedStatus = literal('ok', 'error', 'timeout', 'dropped', 'spend_cap', 'cap_unreadable', 'no_prompt', 'no_model', 'off', 'not_reported', 'ok_stronger');
/** What one observer did with one line of the turn. */
const observed = object({ observer: literal('guard', 'sentiment', 'quality'), seq: num, status: observedStatus });
/** One observer over the whole call: counts of how each line it was due to judge (expected) went. */
const observerSummary = object({
  observer: literal('guard', 'sentiment', 'quality', 'reviewer'),
  state: literal('ok', 'partial', 'not_running', 'off', 'no_prompt', 'no_model', 'spend_cap', 'cap_unreadable', 'failing', 'idle'),
  expected: num,
  counts: recordOf(num),
});
/** Only status is required on the wire; the rest have server defaults. */
const review = object({
  status: literal('ok', 'error', 'timeout', 'spend_cap', 'cap_unreadable', 'no_prompt', 'no_model', 'off', 'empty'),
  summary: optional(str),
  quality: optional(num),
  qualityBy: field('quality_by', optional(str)),
  wentWell: field('went_well', optional(arrayOf(str))),
  wentBadly: field('went_badly', optional(arrayOf(str))),
  questions: optional(arrayOf(object({ seq: nullable(num), about: str }))),
  partial: optional(bool),
  model: optional(str),
  inputTokens: field('input_tokens', optional(num)),
  outputTokens: field('output_tokens', optional(num)),
  costUsd: field('cost_usd', optional(num)),
});
/** A staff review decision with the reviewer's closed reason code and their note (masked by the server). */
const staffReview = object({
  at: nullable(str),
  tool: nullable(str),
  outcome: literal('approved', 'edited', 'rejected'),
  reason: nullable(literal('checks_needed', 'not_eligible', 'team_will_call')),
  note: nullable(str),
});
const turn = object({
  seq: nullable(num),
  at: nullable(str),
  prompt: nullable(prompt),
  steps: rowsOf(step),
  step: optional(nullable(str)), // the step the reply was written in; null when the path no longer reaches back to it
  decisions: rowsOf(decision),
  worker: rowsOf(workerEvent),
  line: optional(str), // the fixed line code said as this reply, by name; absent: the model's own words
  grounding: nullable(grounding),
  timing: nullable(turnTiming),
  observed: optional(rowsOf(observed)),
  heard: optional(arrayOf(num)), // the caller lines this reply answered, by seq
  people: optional(arrayOf(object({ seq: num }))), // what a person said before this reply, by seq; the transcript has the words and the name
  cut: optional(bool),
  // the quality observer's newest verdict, its reason and the tool results it judged against (a non-public one reads "withheld")
  quality: optional(nullable(object({ value: literal('ok', 'weak', 'unverifiable'), reason: str, tools: arrayOf(object({ name: str, result: str })) }))),
});
const gap = object({ code: literal('open_pair', 'missing', 'unversioned'), what: str, seq: optional(nullable(num)) });
/** One node run of the call's flow graph (graph engine only): who decided the move, the prompt version and model it ran on. */
const graphNode = object({
  at: nullable(str), node: str, step: optional(nullable(str)), event: optional(nullable(str)), status: optional(literal('done', 'waiting', 'failed')),
  durationMs: field('duration_ms', optional(nullable(num))), agent: optional(nullable(str)), tool: optional(nullable(str)),
  model: optional(nullable(str)), cost: optional(nullable(num)),
  by: optional(nullable(object({ kind: str, who: optional(nullable(str)) }))),
  prompt: optional(nullable(object({ promptId: field('prompt_id', optional(nullable(str))), promptVersion: field('prompt_version', optional(nullable(str))) }))),
});
/** One observer result, history kept. `turn` is the transcript line judged. `value` and `code` stay open: a new one must not blank the page. */
const signal = object({
  seq: num, at: nullable(str), name: literal('guard', 'sentiment', 'quality', 'supervisor'), value: str, turn: num, reason: str,
  by: optional(nullable(str)), code: optional(nullable(str)), sent: optional(nullable(bool)),
});
/** What call-state actually applied to the call. */
const intervention = object({ kind: literal('coach', 'flag', 'lock'), code: nullable(str), source: str, turn: nullable(num), at: nullable(str) });
const roleCost = object({ role: str, costUsd: field('cost_usd', nullable(num)), priced: bool });
const explainRows = object({
  callId: field('call_id', str),
  turns: rowsOf(turn),
  decisions: literalOr('unknown', 'ok', 'truncated', 'unavailable'),
  worker: literalOr('unknown', 'ok', 'truncated', 'unavailable', 'off'),
  engine: optional(literalOr('unknown', 'direct', 'langgraph')),
  memory: nullable(object({ facts: num, openItems: field('open_items', num) })),
  observers: optional(rowsOf(observerSummary)), // absent: call-state too old to say, so nothing is shown
  review: optional(review),
  gaps: optional(rowsOf(gap)),
  graph: optional(nullable(rowsOf(graphNode))), // absent or null: the call did not run on the graph engine
  reviews: optional(rowsOf(staffReview)), // absent: call-state too old to say
  signals: optional(rowsOf(signal)), // absent: an older backend
  interventions: optional(rowsOf(intervention)),
  cost: nullable(object({ roles: arrayOf(roleCost), totalUsd: field('total_usd', nullable(num)), unpriced: bool })),
});
/** Rows the page could not read, across every list of the story: counted so a hidden turn, lock or review is never silent. */
const DROPPABLE: readonly (readonly [string, Parser<unknown>])[] = [
  ['turns', turn], ['observers', observerSummary], ['gaps', gap], ['graph', graphNode], ['reviews', staffReview], ['signals', signal], ['interventions', intervention],
];
/** Rows dropped inside the turns that were kept: steps, decisions, worker rows and observer results. */
const nestedDropped = (turns: unknown): number => {
  if (!Array.isArray(turns)) return 0;
  return (turns as unknown[]).reduce<number>((n, raw) => {
    try { turn(raw, '$'); } catch { return n; } // a dropped turn is already counted
    const t = raw as Record<string, unknown>;
    return n + droppedOf(step)(t['steps']) + droppedOf(decision)(t['decisions']) + droppedOf(workerEvent)(t['worker']) + droppedOf(observed)(t['observed']);
  }, 0);
};
const callExplain: Parser<ReturnType<typeof explainRows> & { readonly dropped: number }> = (value, path) => {
  const rows = explainRows(value, path);
  const source = value as Record<string, unknown>;
  return { ...rows, dropped: DROPPABLE.reduce((n, [key, item]) => n + droppedOf(item)(source[key]), nestedDropped(source['turns'])) };
};
export type CallExplain = ReturnType<typeof callExplain>;
export type ExplainTurn = CallExplain['turns'][number];
export type Decision = ExplainTurn['decisions'][number];
export type WorkerEvent = ExplainTurn['worker'][number];
export type GraphNode = NonNullable<CallExplain['graph']>[number];
export type ObserverSummary = NonNullable<CallExplain['observers']>[number];
export type Observed = NonNullable<ExplainTurn['observed']>[number];
export type PostCallReview = NonNullable<CallExplain['review']>;
export type StaffReview = NonNullable<CallExplain['reviews']>[number];
export type Signal = NonNullable<CallExplain['signals']>[number];
export type Intervention = NonNullable<CallExplain['interventions']>[number];

export const callExplainEndpoint: Endpoint<'/api/calls/{id}/explain', never, CallExplain> = {
  key: 'callExplain', method: 'GET', path: '/api/calls/{id}/explain', parse: callExplain,
};

/** The reviewer writes after the call ends: keep asking this long for a call that just ended without a review. */
const REVIEW_WAIT_MS = 120_000;
/**
 * A live call refetches every 5 s so the story keeps up (the first load of a session writes one audit row). An ended call
 * is read once, unless `endedAt` says it just ended and its review is still missing.
 */
export const useCallExplain = (id: string, live: boolean, endedAt: string | null = null) =>
  useQuery({
    ...apiQuery(callExplainEndpoint, { params: { id } }),
    refetchOnWindowFocus: false, // every read verifies the worker's audit chain and is rate limited: the poll alone keeps the story fresh
    refetchInterval: (query) => (live || (endedAt !== null && query.state.data?.review === undefined && Date.now() - Date.parse(endedAt) < REVIEW_WAIT_MS) ? 5000 : false),
  });
