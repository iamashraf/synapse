import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, request, arrayOf, bool, field, isApiError, nullable, num, object, optional, str, type Endpoint, type JsonValue, type Parser } from '@/api';

/** The studio's object kinds (synapse/studio/store.py KINDS). */
export const KINDS = ['tool', 'guardrail', 'policy', 'template', 'agent', 'flow', 'binding'] as const;
/** The reason codes the studio policy allows (synapse/studio/conditions.py REASON_CODES). */
export const REASONS = ['manual', 'watch_breach', 'canary_fail', 'superseded', 'retired', 'incident', 'wording', 'other_safe'] as const;
export type Reason = (typeof REASONS)[number];

/** A change's before and after: shown only as JSON text (through UntrustedText), never read field by field. */
const json: Parser<JsonValue> = (value) => value as JsonValue;
/** The masker may null a field it will not pass: read text loosely. */
const text = optional(str);

const pointer = object({ version: str, sha256: str });
const summaryFields = {
  kind: str,
  name: str,
  draftRev: field('draft_rev', nullable(num)),
  latest: nullable(object({ version: str, state: str })),
  test: nullable(pointer),
  live: nullable(object({ version: str, sha256: str, disabled: bool, regate: bool })),
  gate: nullable(str),
};
const summary = object(summaryFields);
const listOf = object({ items: arrayOf(summary), next: nullable(str) });
const issue = object({ code: text, path: text, message: text });
const version = object({
  version: str, sha256: str, state: str, parent: optional(str),
  retiredReason: field('retired_reason', optional(str)), disabled: bool, regate: bool,
  createdBy: field('created_by', str), createdAt: field('created_at', str),
  /** A candidate only: what the release rule needs. `mine`: the viewer wrote part of it, so cannot be the second person. */
  approval: optional(object({ needed: bool, ok: bool, missing: arrayOf(str), mine: bool })),
});
const draft = object({
  rev: num, updatedBy: field('updated_by', str), updatedAt: field('updated_at', str),
  lastValidation: field('last_validation', optional(object({ ok: bool, issues: arrayOf(issue) }))),
});
const detail = object({ ...summaryFields, draft: nullable(draft), versions: object({ items: arrayOf(version), next: nullable(str) }) });
const gate = object({
  version: str, status: str, at: str,
  report: object({ checks: arrayOf(object({ id: str, ok: bool })), modelEval: field('model_eval', str) }),
  /** Not in the studio's gate view today; read when the console adds it. */
  stale: optional(bool),
});
const walk = object({ edges: num, edgesCovered: field('edges_covered', num), issues: arrayOf(str) });
const draftTest = object({ ok: bool, issues: arrayOf(issue), rev: num, walk: optional(walk) });
const keyPath: Parser<string> = (value, path) => arrayOf(json)(value, path).map(String).join('.');
const diff = object({
  from: str, to: str, risk: str, riskRaising: field('risk_raising', bool),
  changes: arrayOf(object({ path: optional(keyPath), op: text, before: optional(json), after: optional(json) })),
});
const history = object({
  items: arrayOf(object({ seq: num, version: str, op: str, from: text, to: text, actor: str, reason: text, at: str })),
  next: nullable(str),
});
const impact = object({ agent: str, flows: arrayOf(object({ name: str, version: str, state: str })) });
const kill = object({ on: bool, reasonCode: field('reason_code', text) });
const stepUp = object({ expiresInSeconds: field('expires_in_seconds', num) });

export type Summary = ReturnType<typeof summary>;
export type Detail = ReturnType<typeof detail>;
export type Version = ReturnType<typeof version>;
export type Gate = ReturnType<typeof gate>;
export type DraftTest = ReturnType<typeof draftTest>;
export type Diff = ReturnType<typeof diff>;
export type HistoryRow = ReturnType<typeof history>['items'][number];
export type Issue = ReturnType<typeof issue>;

const ep = <P extends string, B, R>(key: string, method: Endpoint<P, B, R>['method'], path: P, parse: Parser<R>, search?: string): Endpoint<P, B, R> =>
  ({ key, method, path, parse, ...(search === undefined ? {} : { search }) });
const B = '/api/studio/blocks/{kind}/{name}' as const;
const V = `${B}/versions/{v}` as const;
// Pages hold 25 by default; one fixed larger page, and the screens say when there is more.
const PAGE = 'limit=100';

/** Defined here because src/api/endpoints.ts is shared with other pages. Every key starts with "studio", so one refresh finds them all. */
export const studioEndpoints = {
  blocks: ep<'/api/studio/blocks', never, ReturnType<typeof listOf>>('studioBlocks', 'GET', '/api/studio/blocks', listOf, PAGE),
  block: ep<typeof B, never, Detail>('studioBlock', 'GET', B, detail, PAGE),
  draftTest: ep<`${typeof B}/draft/test`, never, DraftTest>('studioDraftTest', 'POST', `${B}/draft/test`, draftTest),
  publish: ep<`${typeof B}/publish`, never, Version>('studioPublish', 'POST', `${B}/publish`, version),
  gate: ep<`${typeof V}/gate`, never, Gate>('studioGate', 'GET', `${V}/gate`, gate),
  runGate: ep<`${typeof V}/gate`, { readonly confirm: true }, Gate>('studioRunGate', 'POST', `${V}/gate`, gate),
  promoteTest: ep<`${typeof V}/promote/test`, never, Version>('studioPromoteTest', 'POST', `${V}/promote/test`, version),
  promoteLive: ep<`${typeof V}/promote/live`, never, Version>('studioPromoteLive', 'POST', `${V}/promote/live`, version),
  approve: ep<`${typeof V}/approve`, never, Version>('studioApprove', 'POST', `${V}/approve`, version),
  reject: ep<`${typeof V}/reject`, { readonly reason_code: Reason }, Version>('studioReject', 'POST', `${V}/reject`, version),
  rollback: ep<`${typeof B}/rollback`, { readonly to: string }, Version>('studioRollback', 'POST', `${B}/rollback`, version),
  retire: ep<`${typeof V}/retire`, { readonly reason_code: Reason }, Version>('studioRetire', 'POST', `${V}/retire`, version),
  disable: ep<`${typeof V}/disable`, { readonly reason_code: Reason }, Version>('studioDisable', 'POST', `${V}/disable`, version),
  history: ep<`${typeof B}/history`, never, ReturnType<typeof history>>('studioHistory', 'GET', `${B}/history`, history, PAGE),
  kill: ep<'/api/studio/kill-switch', never, ReturnType<typeof kill>>('studioKill', 'GET', '/api/studio/kill-switch', kill),
  setKill: ep<'/api/studio/kill-switch', { readonly on: boolean; readonly reason_code: Reason }, ReturnType<typeof kill>>('studioSetKill', 'PUT', '/api/studio/kill-switch', kill),
  stepUp: ep<'/api/studio/stepup', { readonly password: string; readonly challenge: string }, ReturnType<typeof stepUp>>('studioStepUp', 'POST', '/api/studio/stepup', stepUp),
} as const;

const q = (value: string) => encodeURIComponent(value);
const diffEndpoint = (from: string, to: string) => ep<`${typeof B}/diff`, never, Diff>('studioDiff', 'GET', `${B}/diff`, diff, `from=${q(from)}&to=${q(to)}`);
const impactEndpoint = (v: string) =>
  ep<'/api/studio/blocks/agent/{name}/impact', never, ReturnType<typeof impact>>('studioImpact', 'GET', '/api/studio/blocks/agent/{name}/impact', impact, `version=${q(v)}`);

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).workflowsLayer(r));

export const useBlocks = () => useQuery(apiQuery(studioEndpoints.blocks));
export const useBlock = (kind: string, name: string) => useQuery(apiQuery(studioEndpoints.block, { params: { kind, name } }));
export const useKill = () => useQuery(apiQuery(studioEndpoints.kill));
export const useHistory = (kind: string, name: string) => useQuery(apiQuery(studioEndpoints.history, { params: { kind, name } }));

/** A version with no gate run answers 404: that is "not run", not an error. */
export const useGate = (kind: string, name: string, v: string) =>
  useQuery({ ...apiQuery(studioEndpoints.gate, { params: { kind, name, v } }), retry: false });

// The query string is part of the endpoint here, so it goes in the key too (apiQuery keys by path params only).
export const useDiff = (kind: string, name: string, from: string | null, to: string) => useQuery({
  queryKey: ['studioDiff', kind, name, from, to],
  queryFn: ({ signal }) => request(diffEndpoint(from ?? '', to), { params: { kind, name }, signal }),
  enabled: from !== null && from !== to,
});

/** The impact read is recorded by the studio (promoting an agent live needs it), so it runs only once the panel is opened. */
export const useImpact = (name: string, v: string, opened: boolean) => useQuery({
  queryKey: ['studioImpact', name, v],
  queryFn: ({ signal }) => request(impactEndpoint(v), { params: { name }, signal }),
  enabled: opened,
  staleTime: Infinity,
});

/** After any change: every studio read refetches, except the impact read, which the server records. */
export const refreshStudio = (client: QueryClient) =>
  client.invalidateQueries({ predicate: (query) => String(query.queryKey[0]).startsWith('studio') && query.queryKey[0] !== 'studioImpact' });
export const useRefresh = () => {
  const client = useQueryClient();
  return () => refreshStudio(client);
};

export const notFound = (error: unknown) => isApiError(error) && error.status === 404;
/** If-Match: a draft's rev, or a version's sha256, quoted as an entity tag. */
export const ifMatch = (value: string | number) => ({ 'If-Match': `"${String(value)}"` });
