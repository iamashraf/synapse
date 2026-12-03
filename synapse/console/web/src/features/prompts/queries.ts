import { useQuery, useQueryClient } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, arrayOf, bool, droppedOf, field, literal, nullable, num, object, optional, request, rowsOf, str, type Endpoint, type Parser } from '@/api';
import { recordOf } from '@/api/validate';

/** The closed list of feedback reasons (synapse/console/prompts_api.py CODES). */
export const CODES = ['wrong_answer', 'missed_verification', 'unclear_wording', 'too_long', 'tone', 'policy_breach',
  'unneeded_handoff', 'missed_handoff', 'wrong_refusal', 'good_example', 'other'] as const;
export type Code = (typeof CODES)[number];
export const NOTE_MAX = 200;
export const REASON_MIN = 3;
export const REASON_MAX = 200;

/** The gate report fields come straight from the optimizer's report: a check may be "pass"/"fail" or a boolean. */
const loose: Parser<string | boolean | null> = (value) => (typeof value === 'string' || typeof value === 'boolean' ? value : null);
const count = optional(num);
const evidenceStatus = literal('ok', 'off', 'unavailable');

const agentRow = object({
  agent: str, active: nullable(str), running: nullable(str), pendingRollout: field('pending_rollout', nullable(bool)),
  candidates: num, safetyCritical: field('safety_critical', bool),
});
const agents = object({ agents: rowsOf(agentRow), dropped: field('agents', droppedOf(agentRow)), evidence: evidenceStatus, writable: bool });

const feedback = object({
  id: num, version: str, callId: field('call_id', nullable(str)), code: str, note: str, score: nullable(num),
  improve: bool, author: str, authorRole: field('author_role', str), at: num,
});
const gateCase = object({ id: str, outcome: str, tokens: nullable(num) });
const version = object({
  version: str, state: str, parent: nullable(str), replaced: nullable(str),
  createdAt: field('created_at', str), changedAt: field('changed_at', str), changedBy: field('changed_by', nullable(str)),
  run: optional(str), optimizer: nullable(str), optimizerVersion: field('optimizer_version', nullable(str)),
  datasetSha256: field('dataset_sha256', nullable(str)), costUsd: field('cost_usd', nullable(num)),
  tokenCount: field('token_count', nullable(num)), tokenModel: field('token_model', nullable(str)),
  scores: recordOf(num), modelsPassed: field('models_passed', arrayOf(str)), frozenChange: field('frozen_change', bool),
  safetyCritical: field('safety_critical', bool),
  gate: nullable(object({ decision: loose, checks: loose, heldOut: field('held_out', loose), redTeam: field('red_team', loose), tokensOk: field('tokens_ok', loose), model: loose,
    // the parent's run on the same checks; absent on a gate recorded before the comparison existed
    parentChecks: field('parent_checks', optional(loose)), cases: optional(arrayOf(gateCase)), parentCases: field('parent_cases', optional(arrayOf(gateCase))) })),
  sha256: str,
  promote: nullable(object({ ok: bool, reason: nullable(str) })),
  approval: nullable(object({ needed: bool, requestedBy: field('requested_by', arrayOf(str)), mine: bool })),
  evidence: nullable(object({
    calls: count, refused: count, handoffs: count, guardFlags: field('guard_flags', count), toPerson: field('to_person', count),
    ended: optional(object({ hangup: count, closed: count, expired: count })),
    examples: arrayOf(object({ callId: field('call_id', str), marks: arrayOf(str) })),
    scorecard: object({ scoredCalls: field('scored_calls', num), items: object({ yes: num, partly: num, no: num }) }),
  })),
  feedback: arrayOf(feedback),
});
const release = object({
  id: num, action: str, fromVersion: field('from_version', nullable(str)), toVersion: field('to_version', str),
  actor: str, role: str, reason: str, gateSha: field('gate_sha', nullable(str)), approvals: arrayOf(num), at: num,
});
const detail = object({
  agent: str, active: nullable(str), running: nullable(str), health: str, pendingRollout: field('pending_rollout', nullable(bool)),
  writable: bool, evidence: evidenceStatus,
  rollback: object({ ok: bool, to: nullable(str), reason: nullable(str) }),
  versions: arrayOf(version), releases: arrayOf(release),
});
const diff = object({ from: str, to: str, lines: arrayOf(object({ op: literal('same', 'add', 'del'), text: str })), truncated: bool });
/** 200 released, 202 awaiting_approval (a safety-critical version's first admin), 200 rolled_back. */
const release2xx = object({
  status: str, fromVersion: field('from_version', optional(str)), toVersion: field('to_version', optional(str)),
  requestedBy: field('requested_by', optional(str)),
});
const callPrompts = object({ items: arrayOf(object({ agent: str, version: str })), status: evidenceStatus });

export type AgentRow = ReturnType<typeof agentRow>;
export type Detail = ReturnType<typeof detail>;
export type Version = ReturnType<typeof version>;
export type Feedback = ReturnType<typeof feedback>;
export type Release = ReturnType<typeof release>;
export type Evidence = NonNullable<Version['evidence']>;
export type Gate = NonNullable<Version['gate']>;
export type Diff = ReturnType<typeof diff>;

const ep = <P extends string, B, R>(key: string, method: Endpoint<P, B, R>['method'], path: P, parse: Parser<R>, search?: string): Endpoint<P, B, R> =>
  ({ key, method, path, parse, ...(search === undefined ? {} : { search }) });
const A = '/api/prompts/{agent}' as const;
const V = `${A}/versions/{v}` as const;
export interface FeedbackBody { readonly code: Code; readonly note?: string; readonly improve?: boolean; readonly call_id?: string }

/** Defined here because src/api/endpoints.ts is shared with other pages. Every key starts with "prompts", so one refresh finds them all. */
export const promptsEndpoints = {
  agents: ep<'/api/prompts', never, ReturnType<typeof agents>>('promptsAgents', 'GET', '/api/prompts', agents),
  agent: ep<typeof A, never, Detail>('promptsAgent', 'GET', A, detail),
  feedback: ep<`${typeof V}/feedback`, FeedbackBody, Feedback>('promptsFeedback', 'POST', `${V}/feedback`, feedback),
  promote: ep<`${typeof V}/promote`, { readonly reason: string }, ReturnType<typeof release2xx>>('promptsPromote', 'POST', `${V}/promote`, release2xx),
  rollback: ep<`${typeof V}/rollback`, { readonly reason: string; readonly outcome: 'retired' | 'rejected' }, ReturnType<typeof release2xx>>('promptsRollback', 'POST', `${V}/rollback`, release2xx),
  callPrompts: ep<'/api/calls/{id}/prompts', never, ReturnType<typeof callPrompts>>('promptsCall', 'GET', '/api/calls/{id}/prompts', callPrompts),
} as const;

const q = (value: string) => encodeURIComponent(value);
const diffEndpoint = (from: string, to: string) => ep<`${typeof A}/diff`, never, Diff>('promptsDiff', 'GET', `${A}/diff`, diff, `from=${q(from)}&to=${q(to)}`);

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).promptsLayer(r));

export const useAgents = () => useQuery(apiQuery(promptsEndpoints.agents));
export const useAgent = (agent: string) => useQuery(apiQuery(promptsEndpoints.agent, { params: { agent } }));

// The query string is part of the endpoint here, so it goes in the key too (apiQuery keys by path params only).
export const useDiff = (agent: string, from: string | null, to: string | null) => useQuery({
  queryKey: ['promptsDiff', agent, from, to],
  queryFn: ({ signal }) => request(diffEndpoint(from ?? '', to ?? ''), { params: { agent }, signal }),
  enabled: from !== null && to !== null && from !== to,
});

/** After a release or feedback: the agent list and every agent read refetch. */
export const useRefresh = () => {
  const client = useQueryClient();
  return () => client.invalidateQueries({ predicate: (query) => String(query.queryKey[0]).startsWith('prompts') });
};

/** If-Match: the version file's sha256, quoted as an entity tag (the step-up grant binds it). */
export const ifMatch = (sha: string) => ({ 'If-Match': `"${sha}"` });
