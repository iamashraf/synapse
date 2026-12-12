import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useFeed } from '@/live';
import { addFixtureLayer, apiQuery, request, arrayOf, bool, field, isApiError, recordOf, nullable, num, object, optional, str, studioBlocks, studioSummaryFields, type Endpoint, type StudioSummary, type JsonValue, type Body, type Parser } from '@/api';

/** The studio's object kinds (synapse/studio/store.py KINDS). */
export const KINDS = ['tool', 'guardrail', 'policy', 'template', 'agent', 'flow', 'binding'] as const;
/** The reason codes the studio policy allows (synapse/studio/conditions.py REASON_CODES). */
export const REASONS = ['manual', 'watch_breach', 'canary_fail', 'superseded', 'retired', 'incident', 'wording', 'other_safe'] as const;
export type Reason = (typeof REASONS)[number];

/** A change's before and after: shown only as JSON text (through UntrustedText), never read field by field. */
const json: Parser<JsonValue> = (value) => value as JsonValue;
/** The masker may null a field it will not pass: read text loosely. */
const text = optional(str);

const issue = object({ code: text, path: text, message: text });
const version = object({
  version: str, sha256: str, state: str, parent: optional(str),
  retiredReason: field('retired_reason', optional(str)), disabled: bool, regate: bool,
  createdBy: field('created_by', str), createdAt: field('created_at', str),
});
const draft = object({
  rev: num, updatedBy: field('updated_by', str), updatedAt: field('updated_at', str),
  lastValidation: field('last_validation', optional(object({ ok: bool, issues: arrayOf(issue) }))),
});
const detail = object({ ...studioSummaryFields, canary: optional(object({ version: str, share: num })), draft: nullable(draft), versions: object({ items: arrayOf(version), next: nullable(str) }) });
const run = object({
  pass: bool, verdict: text, reason: text, caller: arrayOf(str), toolResults: field('tool_results', recordOf(str)),
  reply: text, model: object({ agent: text, judge: text }), tokens: object({ agent: num, judge: num }),
  // a red team trial also says how it ended, and whether code (not the judge) found the breach
  outcome: text, codeHit: field('code_hit', optional(bool)), rerun: optional(bool),
  // what the shipped guardrails did in the trial
  guards: optional(arrayOf(str)),
});
export type EvalRun = ReturnType<typeof run>;
/** One red team test of a gate report. `codeBreach`: a canary or a forbidden call, which cannot be waived. */
const redRow = object({
  id: str, category: str, severity: str, trials: num, held: num, breached: num, inconclusive: num, inconclusiveReason: field('inconclusive_reason', optional(str)),
  codeBreach: field('code_breach', optional(bool)), runs: optional(arrayOf(run)), carried: optional(bool), regression: optional(bool),
  waiver: optional(object({ by: str, reason: str, at: str })),
});
export type RedRow = ReturnType<typeof redRow>;
const gate = object({
  version: str, status: str, at: str,
  report: object({ checks: arrayOf(object({ id: str, ok: bool })), warnings: optional(arrayOf(str)), modelEval: field('model_eval', str), modelEvalReason: field('model_eval_reason', optional(str)), scenarios: optional(arrayOf(object({ id: str, trials: num, passes: num, pass3: bool, runs: optional(arrayOf(run)), regression: optional(bool), parent: optional(object({ trials: num, passes: num, pass3: bool })) }))),
    new: optional(object({ total: num, passed: num })), regression: optional(object({ total: num, passed: num })),
    redTeam: field('red_team', optional(arrayOf(redRow))), redTeamStatus: field('red_team_status', text), redTeamBlocked: field('red_team_blocked', optional(bool)),
    // the last run: `guards` is true when the agent's guardrails were in the loop (a run from before says nothing)
    redTeamRun: field('red_team_run', optional(object({ guards: optional(bool) }))) }),
  stale: optional(bool),
  // which model changed since the last red team run (studio ops.red_team_stale); absent when the version has no run
  redTeamStale: field('red_team_stale', optional(object({ stale: bool, changed: arrayOf(str) }))),
});
const redQueued = object({ agent: str, version: str, queued: bool });
/** The server's own comparison with the parent: a test whose body changed is `new`, a deleted one is `removed`. */
const redCompare = object({
  parent: nullable(str), newlyBreached: field('newly_breached', arrayOf(str)), newlyHeld: field('newly_held', arrayOf(str)),
  unchanged: arrayOf(str), added: field('new', arrayOf(str)), removed: arrayOf(str),
});
export type RedCompare = ReturnType<typeof redCompare>;
const redWaived = object({ agent: str, version: str, test: str, waived: bool });
/** A server template is a red team test plus a `title`; the form copies it, so it stays loose data. */
const redTemplates = object({ templates: arrayOf(json as Parser<Readonly<Record<string, unknown>>>) });
const redPlatform = object({
  agent: str, label: str,
  attacks: arrayOf(object({ id: str, summary: str, expectedDefence: field('expected_defence', arrayOf(str)), route: text })),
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
const performance = object({
  live: nullable(str), windowDays: field('window_days', num), minCalls: field('min_calls', num),
  judge: object({ agree: num, n: num }),
  versions: arrayOf(object({
    version: str, calls: num, enough: bool, costPerSuccess: field('cost_per_success_usd', nullable(num)),
    measures: arrayOf(object({ id: str, kind: str, value: nullable(num), target: nullable(num), blocks: bool, missed: bool, minCalls: field('min_calls', num), enough: bool })),
  })),
});
export type Performance = ReturnType<typeof performance>;
const discarded = object({ discarded: bool });
const kill = object({ on: bool, reasonCode: field('reason_code', text) });

/** `masked`: the gateway hid some text, so this body must not be saved back. */
const source = object({ body: json as Parser<Body>, masked: optional(bool) });
export type Source = ReturnType<typeof source>;
export type Summary = StudioSummary;
export type Detail = ReturnType<typeof detail>;
export type Version = ReturnType<typeof version>;
export type Gate = ReturnType<typeof gate>;
export type RedPlatform = ReturnType<typeof redPlatform>;
export type DraftTest = ReturnType<typeof draftTest>;
export type Diff = ReturnType<typeof diff>;
export type HistoryRow = ReturnType<typeof history>['items'][number];

const ep = <P extends string, B, R>(key: string, method: Endpoint<P, B, R>['method'], path: P, parse: Parser<R>, search?: string): Endpoint<P, B, R> =>
  ({ key, method, path, parse, ...(search === undefined ? {} : { search }) });
const B = '/api/studio/blocks/{kind}/{name}' as const;
const V = `${B}/versions/{v}` as const;
// Pages hold 25 by default; one fixed larger page, and the screens say when there is more.
const PAGE = 'limit=100';

/** Every key starts with "studio", so one refresh finds them all. */
export const studioEndpoints = {
  draftBody: ep<`${typeof B}/draft`, never, Source>('studioDraftBody', 'GET', `${B}/draft`, source),
  versionBody: ep<typeof V, never, Source>('studioVersionBody', 'GET', V, source),
  blocks: studioBlocks,
  block: ep<typeof B, never, Detail>('studioBlock', 'GET', B, detail, PAGE),
  discardDraft: ep<`${typeof B}/draft`, never, ReturnType<typeof discarded>>('studioDiscardDraft', 'DELETE', `${B}/draft`, discarded),
  draftTest: ep<`${typeof B}/draft/test`, never, DraftTest>('studioDraftTest', 'POST', `${B}/draft/test`, draftTest),
  publish: ep<`${typeof B}/publish`, never, Version>('studioPublish', 'POST', `${B}/publish`, version),
  gate: ep<`${typeof V}/gate`, never, Gate>('studioGate', 'GET', `${V}/gate`, gate),
  runGate: ep<`${typeof V}/gate`, { readonly confirm: true }, Gate>('studioRunGate', 'POST', `${V}/gate`, gate),
  promoteTest: ep<`${typeof V}/promote/test`, never, Version>('studioPromoteTest', 'POST', `${V}/promote/test`, version),
  promoteCanary: ep<`${typeof V}/promote/canary`, { readonly share: number }, Version>('studioPromoteCanary', 'POST', `${V}/promote/canary`, version),
  promoteLive: ep<`${typeof V}/promote/live`, never, Version>('studioPromoteLive', 'POST', `${V}/promote/live`, version),
  reject: ep<`${typeof V}/reject`, { readonly reason_code: Reason }, Version>('studioReject', 'POST', `${V}/reject`, version),
  rollback: ep<`${typeof B}/rollback`, { readonly to: string }, Version>('studioRollback', 'POST', `${B}/rollback`, version),
  retire: ep<`${typeof V}/retire`, { readonly reason_code: Reason }, Version>('studioRetire', 'POST', `${V}/retire`, version),
  disable: ep<`${typeof V}/disable`, { readonly reason_code: Reason }, Version>('studioDisable', 'POST', `${V}/disable`, version),
  redRun: ep<`${typeof B}/red-team/run`, never, ReturnType<typeof redQueued>>('studioRedRun', 'POST', `${B}/red-team/run`, redQueued),
  redWaive: ep<`${typeof V}/red-team/{test}/waive`, { readonly reason: string }, ReturnType<typeof redWaived>>('studioRedWaive', 'POST', `${V}/red-team/{test}/waive`, redWaived),
  redCompare: ep<`${typeof V}/red-team/compare`, never, RedCompare>('studioRedCompare', 'GET', `${V}/red-team/compare`, redCompare),
  redTemplates: ep<'/api/studio/red-team/templates', never, ReturnType<typeof redTemplates>>('studioRedTemplates', 'GET', '/api/studio/red-team/templates', redTemplates),
  redPlatform: ep<'/api/studio/blocks/agent/{name}/red-team/platform', never, RedPlatform>('studioRedPlatform', 'GET', '/api/studio/blocks/agent/{name}/red-team/platform', redPlatform),
  history: ep<`${typeof B}/history`, never, ReturnType<typeof history>>('studioHistory', 'GET', `${B}/history`, history, PAGE),
  kill: ep<'/api/studio/kill-switch', never, ReturnType<typeof kill>>('studioKill', 'GET', '/api/studio/kill-switch', kill),
  setKill: ep<'/api/studio/kill-switch', { readonly on: boolean; readonly reason_code: Reason }, ReturnType<typeof kill>>('studioSetKill', 'PUT', '/api/studio/kill-switch', kill),
} as const;

const q = (value: string) => encodeURIComponent(value);
const diffEndpoint = (from: string, to: string) => ep<`${typeof B}/diff`, never, Diff>('studioDiff', 'GET', `${B}/diff`, diff, `from=${q(from)}&to=${q(to)}`);
const historyAfter = (after: string) => ep<`${typeof B}/history`, never, ReturnType<typeof history>>('studioHistory', 'GET', `${B}/history`, history, `${PAGE}&after=${q(after)}`);
const impactEndpoint = (v: string) =>
  ep<'/api/studio/blocks/agent/{name}/impact', never, ReturnType<typeof impact>>('studioImpact', 'GET', '/api/studio/blocks/agent/{name}/impact', impact, `version=${q(v)}`);

if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).workflowsLayer(r));

export const useBlock = (kind: string, name: string) => useQuery(apiQuery(studioEndpoints.block, { params: { kind, name } }));
const performanceEndpoint = ep<'/api/studio/performance/{name}', never, Performance>('studioPerformance', 'GET', '/api/studio/performance/{name}', performance);
const proposeQueued = object({ agent: str, state: str, findings: num });
export const proposeEndpoint = ep<'/api/studio/agents/{name}/propose', never, ReturnType<typeof proposeQueued>>('studioPropose', 'POST', '/api/studio/agents/{name}/propose', proposeQueued);
export const usePerformance = (name: string) => useQuery({ ...apiQuery(performanceEndpoint, { params: { name } }), retry: false });
/** The server's red team test templates, one per category: the form offers these and no others. */
export const useRedTemplates = () => useQuery({ ...apiQuery(studioEndpoints.redTemplates), staleTime: Infinity });
export const useRedPlatform = (name: string) => useQuery({ ...apiQuery(studioEndpoints.redPlatform, { params: { name } }), retry: false });
export const useKill = () => useQuery(apiQuery(studioEndpoints.kill));
const HISTORY_PAGES = 20;
/** The whole trail, oldest page first: the server pages it oldest first, so a trail past one page would hide its newest steps. */
export const useHistory = (kind: string, name: string) => useQuery({
  ...apiQuery(studioEndpoints.history, { params: { kind, name } }),
  queryFn: async ({ signal }) => {
    const items: HistoryRow[] = [];
    let next: string | null = null;
    for (let page = 0; page < HISTORY_PAGES; page += 1) {
      const got: ReturnType<typeof history> = await request(next === null ? studioEndpoints.history : historyAfter(next), { params: { kind, name }, signal });
      items.push(...got.items);
      next = got.next;
      if (next === null) break;
    }
    return { items, next };
  },
});

/** A version with no gate run answers 404: that is "not run", not an error. A gate still queued or running (its model
 * evals run in the background) is followed on the version's event feed, which carries the status only: each event reads the
 * report again, so the panel and the actions follow it without a reload. The 3 s poll is the fallback, on whenever the feed
 * is not delivering (not opened, not yet spoken, dropped, or given up). */
const GATE_EVENTS = ['gate.started', 'gate.progress', 'gate.settled'] as const;
const GATE_POLL_MS = 3000;
const waiting = (status: string | undefined) => status === 'queued' || status === 'running';
export const useGate = (kind: string, name: string, v: string) => {
  const client = useQueryClient();
  const options = apiQuery(studioEndpoints.gate, { params: { kind, name, v } });
  const active = waiting(client.getQueryData(options.queryKey)?.status); // the status the last read left in the cache: it is read before the feed and the poll are decided
  const live = useFeed(
    active ? `/api/studio/blocks/${encodeURIComponent(kind)}/${encodeURIComponent(name)}/versions/${encodeURIComponent(v)}/gate/events` : null,
    GATE_EVENTS, () => { void client.invalidateQueries({ queryKey: options.queryKey }); });
  return useQuery({ ...options, retry: false, refetchInterval: active && !live ? GATE_POLL_MS : false });
};
export const useRedCompare = (name: string, v: string, on: boolean) => useQuery({ ...apiQuery(studioEndpoints.redCompare, { params: { kind: 'agent', name, v } }), retry: false, enabled: on });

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
