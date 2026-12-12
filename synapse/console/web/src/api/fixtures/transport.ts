/**
 * The fixture adapter: a Transport that answers from typed fake data, so every screen can be built
 * and shown with no backend. It goes through the same request(), JSON and shape checks as the real
 * thing, and it can be told to be slow, empty, broken or forbidden (see Scenario).
 */
import type { Method } from '../endpoints';
import { DISPOSITIONS } from '../schemas';
import type { Transport, TransportRequest } from '../transport';
import { assistantFixture } from './assistant';
import { fixtureHeartbeat, fixtureSetPresence, fixtureAccept, fixtureEndCall, fixtureHandBack, fixtureMine, fixtureOffers, fixtureOwns, fixtureResolve, fixtureSpoke, fixtureSpoken, fixtureTakeOver, fixtureTransfer, fixtureTransferRefusal, fixtureTransferTargets, fixtureWrapped } from './desk';
import { fixtureApprovalList, fixtureClaim, fixtureCoach, fixtureCorrect, fixtureCorrection, fixtureDecide } from './approvals';
import { fixtureLatency, fixtureStudioLines, getFixtureUser } from './control';
import { fixtureGraphOnly } from './stateFlows';
import { angryDetail, angryExplain } from './story';
import {
  callList, currentFlowList, fixtureCallDetails, fixtureCalls, fixtureSaveDraft, fixtureStaleMarker, wireCallDetail, wireCallList, fixtureCatalogue, fixtureBind, fixtureFlowVersion, fixtureLatest, fixturePublish, fixtureReject, currentLines,
  currentRetrieval, fixtureSaveRetrieval, RETRIEVAL_EMBEDDINGS, RETRIEVAL_SAMPLING, RETRIEVAL_SCOPES, fixtureUsers, fixtureValidate,
} from './data';
import type { RetrievalBody, BindBody, DraftBody, FlowGraph, Me, PresenceAck } from '../types';

interface Reply {
  readonly status: number;
  readonly body?: unknown;
}

interface Context {
  readonly params: Readonly<Record<string, string>>;
  readonly body: unknown;
  readonly permissions: readonly string[];
  readonly headers: Readonly<Record<string, string>>;
  readonly empty: boolean;
  readonly scenario: string | undefined;
  readonly query: URLSearchParams;
}

interface Route {
  readonly method: Method;
  readonly pattern: RegExp;
  readonly names: readonly string[];
  readonly needs?: string;
  readonly handle: (context: Context) => Reply;
}

function route(method: Method, path: string, handle: Route['handle'], needs?: string): Route {
  const names: string[] = [];
  const source = path.replace(/\{(\w+)\}/g, (_, name: string) => {
    names.push(name);
    return '([^/]+)';
  });
  return { method, pattern: new RegExp(`^${source}$`), names, handle, ...(needs === undefined ? {} : { needs }) };
}

function meWire({ id, name, role, liveUpdates, passwordChangeRequired, home, ...rest }: Me) {
  return { user: { id, name, role }, ...rest, ...(home === null ? {} : { home }), live_updates: liveUpdates, must_change_password: passwordChangeRequired };
}

function failure(status: number, code: string, message: string, details?: Record<string, unknown>): Reply {
  return { status, body: { error: { code, message, ref: 'e-7f31c2', ...(details === undefined ? {} : { details }) } } };
}

const wireVersionInfo = <T extends { createdAt: string }>({ createdAt, ...rest }: T) => ({ ...rest, created_at: createdAt });
const wireBinding = ({ testOnly, ...rest }: { readonly testOnly: boolean; readonly line: string; readonly version: string }) => ({ ...rest, test_only: testOnly });
const wireLine = <T extends { testOnly: boolean; boundAt: string | null }>({ testOnly, boundAt, ...rest }: T) => ({ ...rest, test_only: testOnly, bound_at: boundAt });
const wireCatalogue = (c: typeof fixtureCatalogue) => ({
  step_types: c.stepTypes,
  agents: c.agents.map(({ promptVersion, ...rest }) => ({ ...rest, prompt_version: promptVersion })),
  tools: c.tools.map(({ stateChanging, sideEffect, ...rest }) => ({ ...rest, state_changing: stateChanging, side_effect: sideEffect })),
  lines: c.lines,
  limits: c.limits,
});

const can = (permissions: readonly string[], ...actions: string[]) => actions.filter((a) => permissions.includes(a));

/** Marker rule: a version whose sha contains "refuse", or one that was rejected, cannot be published or bound. Reasons are the gateway's snake_case codes. */
const refuseReasons = (name: string, version: string, use: 'publish' | 'bind'): string[] => {
  const found = fixtureFlowVersion(name, version);
  if (found === undefined) return [];
  const reasons: string[] = [];
  if (use === 'publish') {
    if (found.state !== 'candidate') reasons.push('not_a_candidate');
    else if (found.sha256.includes('refuse')) reasons.push('validation_failed');
  } else {
    if (found.state === 'candidate') reasons.push('version_candidate');
    if (found.state === 'rejected') reasons.push('version_rejected');
    if (found.sha256.includes('refuse')) reasons.push('version_unverified');
  }
  return reasons;
};


const assistantReply = (outcome: ReturnType<typeof assistantFixture.create>): Reply =>
  outcome.ok ? { status: outcome.status, body: outcome.body } : failure(outcome.error.status, outcome.error.code, outcome.error.message);

const outcomeReply = ({ status, body, code }: { readonly status: number; readonly body?: unknown; readonly code?: string }): Reply =>
  code === undefined ? { status, body } : failure(status, code, 'The request conflicts with the current state.');

/** call-state's staff user: the console login name, lower-cased (review_routes.py who()). */
const staffName = () => fixtureUsers[getFixtureUser()].name.toLowerCase();

let myPresence: PresenceAck['presence'] = 'ready';

const routes: readonly Route[] = [
  route('GET', '/api/me', () => ({ status: 200, body: meWire(fixtureUsers[getFixtureUser()]) })),
  route('GET', '/api/health', () => ({ status: 200, body: { ok: true, dev_banner: true } })),
  route('PUT', '/api/me/presence', ({ body }) => {
    const wanted = (body as { presence?: unknown } | undefined)?.presence;
    if (wanted !== 'ready' && wanted !== 'not_ready') return failure(422, 'invalid_presence', 'Presence must be ready or not ready.');
    myPresence = wanted;
    return { status: 200, body: { presence: myPresence } };
  }, 'calls.read'),
  route('GET', '/api/calls', ({ empty }) => ({ status: 200, body: wireCallList(callList(empty ? [] : fixtureCalls)) }), 'calls.watch'),
  route('GET', '/api/calls/{id}', ({ params }) => {
    if (params['id'] === angryDetail.id) return { status: 200, body: angryDetail }; // the call story's showcase; not on the wall
    const found = fixtureCallDetails.find((call) => call.id === params['id']);
    if (!found) return failure(404, 'not_found', 'There is no such call.');
    const person = fixtureSpoken(found.id).map((text) => ({ at: new Date().toISOString(), who: 'person' as const, text }));
    return { status: 200, body: wireCallDetail({ ...found, transcript: [...found.transcript, ...person] }) };
  }, 'calls.read'),
  route('GET', '/api/calls/{id}/actions', ({ params, empty }) => ({
    status: 200,
    body: { call_id: params['id'], truncated: false, items: empty ? [] : [
      { at: '2026-11-22T10:01:21Z', action: 'freeze_card', outcome: 'done' },
      { at: '2026-11-22T10:02:40Z', action: 'order_card', outcome: 'done' },
    ] },
  }), 'calls.watch'),
  route('GET', '/api/calls/{id}/refusals', ({ params, empty }) => ({
    status: 200,
    body: { call_id: params['id'], items: empty ? [] : [
      { at: '2026-11-22T10:00:30Z', action: 'otp_verify', outcome: 'refused' },
      { at: '2026-11-22T10:01:05Z', action: 'voice_verify', outcome: 'refused' },
      { at: '2026-11-22T10:01:40Z', action: 'guard_lock', outcome: 'refused' },
    ] },
  }), 'calls.watch'),
  route('GET', '/api/calls/{id}/turns', ({ params, empty }) => ({
    status: 200,
    body: { call_id: params['id'], items: empty ? [] : [
      { seq: 1, at: '2026-11-22T10:00:08Z', end_of_turn_s: 0.68, first_audio_s: 1.42, stt_s: [0.28], llm_ttft_s: [0.91], tts_ttfb_s: [0.11],
        input_tokens: 1412, cache_read_tokens: 0, cache_creation_tokens: 1318 },
      { seq: 3, at: '2026-11-22T10:00:31Z', end_of_turn_s: 2.51, first_audio_s: 2.87, stt_s: [0.33], llm_ttft_s: [1.12, 0.74], tts_ttfb_s: [0.12],
        input_tokens: 96, cache_read_tokens: 5460, cache_creation_tokens: 210 },
    ], context: empty ? [] : [{ at: '2026-11-22T10:00:20Z', kind: 'compacted' }] },
  }), 'calls.watch'),
  route('GET', '/api/calls/{id}/explain', ({ params, empty }) => {
    if (params['id'] === angryDetail.id) return { status: 200, body: angryExplain };
    const pin = { agent: 'front_door', version: 'v007', sha256: '3f'.repeat(32), flow: 'lost_card_line@3' };
    const turn = (seq: number, at: string, rest: object) => ({ seq, at, prompt: pin, steps: [], decisions: [], worker: [], line: null, grounding: null, timing: null, ...rest });
    return {
      status: 200,
      body: { call_id: params['id'], decisions: 'ok', worker: 'ok', engine: 'langgraph', memory: { facts: 2, open_items: 0 },
        cost: { roles: [{ role: 'voice', requests: 4, input: 3200, cache_read: 2400, cache_creation: 0, output: 210, cost_usd: 0.0041, priced: true, calls: 1, hit_rate: 0.43 }], total_usd: 0.0041, unpriced: false },
        observers: [
          { observer: 'guard', state: 'ok', expected: 2, counts: { ok: 2 } },
          { observer: 'sentiment', state: 'partial', expected: 2, counts: { ok: 1, timeout: 1 } },
          { observer: 'quality', state: 'ok', expected: 1, counts: { ok: 1 } },
          { observer: 'reviewer', state: 'ok', expected: 1, counts: { ok: 1 } },
        ],
        review: { status: 'ok', summary: 'The caller reported a lost card; it was frozen after a one-time code check.', quality: 4, quality_by: 'done',
          went_well: ['Froze the card after the caller confirmed'], went_badly: ['The first code check failed without a clear retry prompt'],
          questions: [{ seq: 1, about: 'Whether to offer a second code before a hand-off' }], partial: false,
          model: 'claude-haiku-4-5', input_tokens: 1840, output_tokens: 212, cost_usd: 0.0029 },
        graph: empty ? [] : [
          { at: '2026-11-22T10:00:02Z', node: 'greet__enter', step: 'greet', event: 'start', status: 'done', duration_ms: 12, by: { kind: 'clock' } },
          { at: '2026-11-22T10:00:20Z', node: 'lost_card__enter', step: 'lost_card', event: 'handoff', status: 'done', duration_ms: 840, by: { kind: 'assistant' }, model: 'claude-haiku-4-5', prompt: { prompt_id: 'lost_card', prompt_version: 'v007' } },
          { at: '2026-11-22T10:00:31Z', node: 'help__wait', step: 'help', event: 'start', status: 'waiting', by: { kind: 'caller' } },
        ],
        turns: empty ? [] : [
          turn(1, '2026-11-22T10:00:08Z', {
            observed: [{ observer: 'guard', seq: 1, status: 'ok' }, { observer: 'sentiment', seq: 1, status: 'ok' }],
            decisions: [{ at: '2026-11-22T10:00:07Z', action: 'otp_verify', outcome: 'refused', reason: 'code wrong', rules: [], step: null, policy_sha256: null }],
            timing: { seq: 1, at: '2026-11-22T10:00:08Z', end_of_turn_s: 0.68, first_audio_s: 1.42, stt_s: [0.28], llm_ttft_s: [0.91], tts_ttfb_s: [0.11], cost_usd: 0.0012 },
          }),
          turn(3, '2026-11-22T10:00:31Z', {
            prompt: { ...pin, agent: 'lost_card', released_by: 'Ada Admin', released_at: '2026-11-21T16:00:00Z' },
            timing: { seq: 3, at: '2026-11-22T10:00:31Z', end_of_turn_s: 2.51, first_audio_s: 2.87, stt_s: [0.33], llm_ttft_s: [1.12, 0.74], tts_ttfb_s: [0.12],
              model: 'claude-haiku-4-5', input_tokens: 96, cache_read_tokens: 5460, cache_creation_tokens: 210, output_tokens: 84, cost_usd: 0.0021,
              memory_reads: { fact: 2 }, memory_sources: [{ kind: 'fact', at: '2026-11-20' }], tools: [{ name: 'card_status', s: 0.21, attempts: 1, outcome: 'ok' }] },
            observed: [{ observer: 'guard', seq: 2, status: 'ok' }, { observer: 'sentiment', seq: 2, status: 'timeout' }, { observer: 'quality', seq: 3, status: 'ok' }],
            steps: [{ step: 'lost_card', event: 'handoff', at: '2026-11-22T10:00:20Z' }],
            decisions: [{ at: '2026-11-22T10:00:20Z', action: 'handoff', outcome: 'allowed', reason: null, rules: [], step: 'lost_card', policy_sha256: null }],
            worker: [{ at: '2026-11-22T10:00:24.310000Z', action: 'tools.call', outcome: 'success', reason: 'tool_ok', tool: 'card_status' }],
            grounding: { status: 'answered', gate_score: 0.82, sources: [{ document: 'Card help', heading_path: 'Lost or stolen', effective_date: '2026-01-01' }], checks: { citation: 'pass', figures: 'pass', advice: 'pass', currency: 'pass' } },
          }),
        ] },
    };
  }, 'calls.watch'),
  route('GET', '/api/audit', ({ empty, scenario }) => {
    const items = empty ? [] : [
      { ts: '2026-11-22T10:01:05.000000Z', actor: 'callstate', action: 'voice_verify', resource: 'call:~a1b2c3', outcome: 'refused', reason: null },
      { ts: '2026-11-22T10:00:12.000000Z', actor: 'u-sup-1', actor_name: 'Sol Supervisor', action: 'answers.review', resource: 'answer:a-1', outcome: 'success', reason: 'reviewed' },
    ];
    return { status: 200, body: { items, total: items.length, limit: 25, offset: 0, chain: 'ok', refusals: scenario === 'refusals_unavailable' ? 'unavailable' : scenario === 'refusals_off' ? 'off' : 'ok' } };
  }, 'audit.read'),
  route('GET', '/api/audit/verify', () => ({ status: 200, body: { status: 'verified', segments: 1, rows: 2, code: null } }), 'audit.read'),
  route('POST', '/api/login', ({ body }) => {
    const { username, password } = (body ?? {}) as { username?: unknown; password?: unknown };
    if (typeof username !== 'string' || username === '' || typeof password !== 'string' || password === '' || password === 'wrong') {
      return failure(401, 'invalid_credentials', 'Check your username and password.');
    }
    return { status: 204 };
  }),
  route('POST', '/api/logout', () => ({ status: 204 })),
  route('GET', '/api/catalogue', ({ empty }) => ({
    status: 200,
    body: wireCatalogue(empty ? { ...fixtureCatalogue, stepTypes: [], agents: [], tools: [], lines: [] } : fixtureCatalogue),
  }), 'flows.read'),
  route('GET', '/api/flows', ({ empty, permissions }) => ({
    status: 200,
    body: {
      items: empty ? [] : currentFlowList().items.map(({ bindings, ...f }) => ({ ...f, versions: f.versions.map(wireVersionInfo), bindings: (bindings ?? []).map(wireBinding), can: can(permissions, 'flows.read', 'flows.draft', 'flows.publish') })),
      next: null,
    },
  }), 'flows.read'),
  route('GET', '/api/flows/{name}/versions/{version}', ({ params, empty, permissions }) => {
    const found = empty ? undefined : fixtureFlowVersion(params['name'] ?? '', params['version'] ?? '');
    return found ? { status: 200, body: { ...found, can: can(permissions, 'flows.read', 'flows.draft', 'flows.publish') } } : failure(404, 'not_found', 'There is no such flow version.');
  }, 'flows.read'),
  route('POST', '/api/flows/validate', ({ body }) => {
    const graph = (body as { graph?: FlowGraph } | undefined)?.graph;
    return graph ? { status: 200, body: fixtureValidate(graph) } : failure(422, 'invalid_body', 'A graph is required.');
  }, 'flows.draft'),
  route('POST', '/api/flows/{name}/drafts', ({ params, body }) => {
    const { graph, base, layout } = (body ?? {}) as Partial<DraftBody>;
    if (!graph) return failure(422, 'invalid_body', 'A graph is required.');
    const latest = fixtureLatest(params['name'] ?? '');
    if (fixtureStaleMarker(params['name'] ?? '', graph, base) || (base !== null && base !== undefined && base.version !== latest?.version)) {
      return failure(409, 'stale_base', 'A newer version exists. Reload before saving.');
    }
    const check = fixtureValidate(graph);
    if (!check.ok) return failure(400, 'invalid_flow', 'The flow has errors.', { issues: check.issues });
    const saved = fixtureSaveDraft(params['name'] ?? '', graph, layout ?? null);
    return { status: 201, body: { ...saved, state: 'candidate' } };
  }, 'flows.draft'),
  route('POST', '/api/flows/{name}/versions/{version}/publish', ({ params, empty }) => {
    const name = params['name'] ?? '';
    const version = params['version'] ?? '';
    const found = fixtureFlowVersion(name, version);
    if (!found) return failure(404, 'not_found', 'There is no such flow version.');
    const reasons = refuseReasons(name, version, 'publish');
    if (reasons.length > 0) return failure(409, 'publish_refused', 'This version cannot be published.', { reasons });
    // The gateway's refusal for a graph-only flow while the graph engine is off (synapse/console/flows_api.py, flow.gate.GRAPH_ENGINE_OFF).
    if (fixtureGraphOnly(found.graph)) {
      return failure(409, 'publish_refused', 'The gate refused this version: this flow uses typed state, set, when or a call step. Only the graph engine can run these, and it is off: FLOW_EXEC is not set to graph.', { reasons: ['graph_engine_off'] });
    }
    const checks = empty ? [] : [{ name: 'validation', ok: true, detail: 'no issues' }, { name: 'agents_active', ok: true, detail: 'front_door, lost_card' }, { name: 'walk', ok: true, detail: '6 of 6 edges covered' }];
    fixturePublish(name, version);
    return { status: 200, body: { state: 'active', gate: { ok: true, checks } } };
  }, 'flows.publish'),
  route('POST', '/api/flows/{name}/versions/{version}/reject', ({ params }) => {
    const name = params['name'] ?? '';
    const version = params['version'] ?? '';
    if (!fixtureFlowVersion(name, version)) return failure(404, 'not_found', 'There is no such flow version.');
    fixtureReject(name, version);
    return { status: 200, body: {} };
  }, 'flows.publish'),
  route('GET', '/api/lines', ({ empty, permissions }) => ({
    status: 200,
    body: { items: empty ? [] : currentLines().map((l) => ({ ...wireLine(l), can: can(permissions, 'lines.read', 'lines.bind') })), next: null },
  }), 'lines.read'),
  route('GET', '/api/lines/shadowed', ({ empty }) => ({
    status: 200,
    body: { items: empty ? [] : [{ line: 'cards_help', reason: 'number', reaches: 'main' }, { line: 'main', reason: 'line_id', reaches: 'main' }] },
  }), 'lines.read'),
  route('POST', '/api/lines/{id}/bind', ({ params, body, permissions }) => {
    const line = currentLines().find((l) => l.id === params['id']);
    if (!line) return failure(404, 'not_found', 'There is no such line.');
    const { flow, version, expected, number } = (body ?? {}) as Partial<BindBody>;
    if (flow === undefined || version === undefined || expected === undefined) return failure(422, 'invalid_body', 'Flow, version and expected are required.');
    if (expected.flow !== line.flow || expected.version !== line.version) {
      return failure(409, 'stale_binding', 'The line was bound to something else meanwhile.');
    }
    if (!fixtureFlowVersion(flow, version)) return failure(404, 'not_found', 'There is no such flow version.');
    const reasons = refuseReasons(flow, version, 'bind');
    if (reasons.length > 0) return failure(409, 'bind_refused', 'This version cannot be bound.', { reasons });
    const bare = (n: string | null) => n?.replaceAll(' ', '') ?? null;
    if (number != null && currentLines().some((l) => l.id !== line.id && bare(l.number) === bare(number))) return failure(409, 'number_taken', 'That number is already on another line.');
    fixtureBind(line.id, flow, version, number);
    return { status: 200, body: { ...wireLine({ ...line, flow, version, ...(number === undefined ? {} : { number }), boundAt: new Date().toISOString() }), can: can(permissions, 'lines.read', 'lines.bind') } };
  }, 'lines.bind'),
  route('GET', '/api/retrieval/settings', () => ({ status: 200, body: { items: currentRetrieval(), embeddings: RETRIEVAL_EMBEDDINGS, sampling: RETRIEVAL_SAMPLING } }), 'retrieval.read'),
  // The same rules as synapse/console/retrieval_api.py: the bounds and one sampler.
  route('PUT', '/api/retrieval/settings/{scope}', ({ params, body }) => {
    const scope = RETRIEVAL_SCOPES.find((s) => s.scope === params['scope']);
    if (!scope) return failure(404, 'not_found', 'Nothing was found here.');
    const b = (body ?? {}) as Partial<RetrievalBody>;
    const { top_k: k, temperature: t = null, top_p: p = null } = b;
    if (typeof k !== 'number' || !Number.isInteger(k) || k < 1 || k > 6
      || (t !== null && (typeof t !== 'number' || t < 0 || t > 1)) || (p !== null && (typeof p !== 'number' || p <= 0 || p > 1)) || (t !== null && p !== null)) {
      return failure(422, 'invalid_request', 'The request has the wrong shape.');
    }
    const { chunk_tokens: ct = 320, chunk_overlap: co = 60, embedding: em = 'bge-small-en-v1.5' } = b;
    if (!Number.isInteger(ct) || ct < 64 || ct > 480 || !Number.isInteger(co) || co < 0 || co > ct / 2) return failure(422, 'invalid_request', 'The request has the wrong shape.');
    if (!RETRIEVAL_EMBEDDINGS.includes(em)) return failure(422, 'embedding_unknown', 'That embedding model is not installed.');
    if (!RETRIEVAL_SAMPLING && (t !== null || p !== null)) return failure(422, 'sampling_unsupported', 'The model that answers knowledge questions does not accept temperature or top-p. Leave both empty.');
    const settings = { top_k: k, temperature: t, top_p: p, method: b.method ?? 'fused', min_score: b.min_score ?? null, chunk_tokens: ct, chunk_overlap: co, embedding: em, answer_cache: b.answer_cache ?? true, cache_similarity: b.cache_similarity ?? 0.95 };
    fixtureSaveRetrieval(scope.scope, settings);
    return { status: 200, body: { scope: scope.scope, settings, reindex: false } };
  }, 'retrieval.write'),
  route('POST', '/api/studio/chat/sessions', () => assistantReply(assistantFixture.create()), 'studio.chat'),
  route('DELETE', '/api/studio/chat/sessions/{s}', ({ params }) => assistantReply(assistantFixture.end(params['s'] ?? '')), 'studio.chat'),
  route('POST', '/api/studio/chat/sessions/{s}/messages', ({ params, body }) => assistantReply(assistantFixture.post(params['s'] ?? '', body)), 'studio.chat'),
  route('GET', '/api/studio/chat/sessions/{s}/messages', ({ params }) => assistantReply(assistantFixture.messages(params['s'] ?? '')), 'studio.chat'),
  route('GET', '/api/studio/chat/sessions/{s}/proposals', ({ params }) => assistantReply(assistantFixture.proposals(params['s'] ?? '')), 'studio.chat'),
  route('GET', '/api/studio/drafts/{kind}/{name}', ({ params }) => assistantReply(assistantFixture.draft(params['kind'] ?? '', params['name'] ?? '')), 'studio.chat'),
  route('POST', '/api/studio/drafts/{kind}/{name}/submit', ({ params, body }) => assistantReply(assistantFixture.submit(params['kind'] ?? '', params['name'] ?? '', body)), 'studio.chat'),
  route('PUT', '/api/studio/drafts/flow/{name}', ({ params, body, headers }) => assistantReply(assistantFixture.save(params['name'] ?? '', body, headers['If-Match'], headers['If-None-Match'])), 'studio.build'),
  route('GET', '/api/studio/flow-catalogue', () => ({ status: 200, body: wireCatalogue(fixtureCatalogue) }), 'studio.read'),
  route('POST', '/api/studio/flow-check', ({ body }) => {
    const graph = (body as { graph?: FlowGraph } | undefined)?.graph;
    return graph ? { status: 200, body: fixtureValidate(graph) } : failure(422, 'invalid_request', 'The request has the wrong shape.');
  }, 'studio.build'),
  route('GET', '/api/studio/lines', () => ({ status: 200, body: { items: fixtureStudioLines() } }), 'studio.read'),
  route('GET', '/api/studio/blocks', ({ query }) => assistantReply(assistantFixture.blocks(query.get('after'), Number(query.get('limit') ?? 25))), 'studio.read'),
  route('GET', '/api/studio/blocks/flow/{name}/versions/{version}', ({ params }) => assistantReply(assistantFixture.version(params['name'] ?? '', params['version'] ?? '')), 'studio.read'),
  route('POST', '/api/studio/chat/transcribe', ({ body }) => assistantReply(assistantFixture.transcribe(body)), 'studio.chat'),
  route('POST', '/api/studio/chat/sessions/{s}/proposals/{p}/accept', ({ params, body }) => assistantReply(assistantFixture.accept(params['s'] ?? '', params['p'] ?? '', body)), 'studio.chat'),
  route('PUT', '/api/agent/presence', ({ body }) => {
    const wanted = (body as { state?: unknown } | undefined)?.state;
    const reason = (body as { reason?: unknown } | undefined)?.reason;
    // Mirrors callstate valid_move: no hand-over while on a call, and Away needs one of four reasons.
    if (fixtureMine()['presence'] !== null) return failure(422, 'move_not_allowed', 'That move is not allowed.');
    if (wanted === 'not_ready' && !(typeof reason === 'string' && ['break', 'meal', 'training', 'meeting'].includes(reason))) return failure(422, 'move_not_allowed', 'Away needs a reason.');
    if (wanted === 'ready' || wanted === 'not_ready' || wanted === 'offline') fixtureSetPresence(wanted, reason);
    return wanted === 'ready' || wanted === 'not_ready' || wanted === 'offline' ? { status: 200, body: { state: wanted } } : failure(422, 'invalid_body', 'State must be ready, not_ready or offline.');
  }, 'desk.handle'),
  route('POST', '/api/agent/heartbeat', () => ({ status: 200, body: fixtureHeartbeat() }), 'desk.handle'),
  route('POST', '/api/agent/leaving', () => ({ status: 200, body: { ok: true } }), 'desk.handle'),
  route('GET', '/api/agent/escalations/offers', ({ empty }) => ({ status: 200, body: { offers: empty ? [] : fixtureOffers() } }), 'desk.handle'),
  route('GET', '/api/agent/escalations/mine', () => ({ status: 200, body: fixtureMine() }), 'desk.handle'),
  route('POST', '/api/agent/escalations/{eid}/accept', ({ params }) => {
    const eid = params['eid'] ?? '';
    const found = fixtureOffers().some((offer) => offer['eid'] === eid) ? fixtureAccept(eid) : undefined;
    if (!found) return failure(403, 'not_offered_to_you', 'This handoff is not offered to you.');
    fixtureResolve(eid);
    return { status: 200, body: found };
  }, 'desk.handle'),
  route('POST', '/api/agent/escalations/{eid}/decline', ({ params }) => {
    const eid = params['eid'] ?? '';
    fixtureResolve(eid);
    return { status: 200, body: { eid, state: 'declined' } };
  }, 'desk.handle'),
  route('POST', '/api/agent/escalations/{eid}/say', ({ params, body }) => {
    const text = (body as { text?: unknown } | undefined)?.text;
    if (typeof text !== 'string' || text.trim() === '' || text.length > 1000) return failure(422, 'invalid_request', 'The request is not valid.');
    if (!fixtureOwns(params['eid'] ?? '')) return failure(409, 'conflict', 'The request conflicts with the current state.');
    fixtureSpoke(params['eid'] ?? '', text);
    return { status: 200, body: { ok: true } };
  }, 'desk.handle'),
  route('POST', '/api/agent/escalations/{eid}/end', ({ params, body }) => fixtureHandBack(params['eid'] ?? '', body), 'desk.handle'),
  route('POST', '/api/agent/escalations/{eid}/end-call', ({ params }) => fixtureEndCall(params['eid'] ?? ''), 'desk.handle'),
  route('GET', '/api/agent/escalations/{eid}/transfer-targets', ({ params }) => fixtureTransferTargets(params['eid'] ?? ''), 'desk.transfer'),
  route('POST', '/api/agent/escalations/{eid}/transfer', ({ params, body }) => fixtureTransfer(params['eid'] ?? '', (body as { qid?: unknown } | undefined)?.qid), 'desk.transfer'),
  route('GET', '/api/agent/aside', () => ({ status: 200, body: { aside: null } }), 'desk.handle'),
  route('POST', '/api/calls/{id}/monitor', ({ body }) => {
    const mode = (body as { mode?: unknown } | undefined)?.mode;
    return mode === 'listen' || mode === 'whisper'
      ? { status: 200, body: { mode, ws_url: 'wss://fixture.invalid', expires_in: 60, listen: 'fixture-token', aside: mode === 'whisper' ? 'fixture-token' : null } }
      : failure(422, 'invalid_request', 'The request is not valid.');
  }, 'calls.monitor'),
  route('POST', '/api/calls/{id}/monitor/renew', () => ({ status: 200, body: { ok: true } }), 'calls.monitor'),
  route('POST', '/api/calls/{id}/take-over', ({ params, scenario }) => {
    const call = fixtureCallDetails.find((c) => c.id === params['id']);
    return fixtureTakeOver(params['id'] ?? '', call !== undefined && call.state !== 'ended', scenario);
  }, 'calls.take_over'),
  route('DELETE', '/api/calls/{id}/monitor', () => ({ status: 200, body: { ok: true } }), 'calls.monitor'),
  route('POST', '/api/agent/wrapup', ({ body }) => {
    const disposition = (body as { disposition?: unknown } | undefined)?.disposition;
    return typeof disposition === 'string' && (DISPOSITIONS as readonly string[]).includes(disposition)
      ? (fixtureWrapped(), { status: 200, body: { state: 'ready', disposition } })
      : failure(422, 'invalid_disposition', 'That disposition is not allowed.');
  }, 'desk.handle'),
  route('GET', '/api/approvals', ({ empty }) => ({ status: 200, body: empty ? { approvals: [], server_time: Date.now() / 1000 } : fixtureApprovalList() }), 'approvals.decide'),
  route('POST', '/api/approvals/{rid}/claim', ({ params, body }) => outcomeReply(fixtureClaim(params['rid'] ?? '', body, staffName())), 'approvals.decide'),
  route('POST', '/api/approvals/{rid}/decide', ({ params, body }) => outcomeReply(fixtureDecide(params['rid'] ?? '', body, staffName())), 'approvals.decide'),
  route('POST', '/api/calls/{id}/coach', ({ params, body }) => outcomeReply(fixtureCoach(params['id'] ?? '', body)), 'calls.coach'),
  route('GET', '/api/calls/{id}/correction', ({ params }) => outcomeReply(fixtureCorrection(params['id'] ?? '')), 'calls.correct'),
  route('POST', '/api/calls/{id}/correct', ({ params, body }) => outcomeReply(fixtureCorrect(params['id'] ?? '', body)), 'calls.correct'),
];

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

function respond({ status, body }: Reply): Response {
  // A 204 has no body, and Response refuses one.
  const text = body === undefined ? null : JSON.stringify(body);
  return new Response(text, { status, headers: { 'Content-Type': 'application/json' } });
}

function handle(request: TransportRequest): Reply {
  const { pathname: path, searchParams: query } = new URL(request.url, 'http://fixture.invalid');
  if (request.scenario === 'error') {
    return failure(500, 'internal', 'Fixture failure');
  }
  if (request.scenario === 'unavailable') return failure(503, 'not_configured', 'The service is not configured.');
  if (request.scenario === 'flows_busy') return failure(409, 'flows_busy', 'The flows are being changed by someone else. Try again in a moment.');
  if (request.scenario === 'down' && path.startsWith('/api/agent/')) return failure(503, 'dependency_down', 'The agent desk is not available right now.');
  if (request.scenario?.startsWith('transfer_') && path.endsWith('/transfer')) {
    const refused = fixtureTransferRefusal(request.scenario);
    if (refused) return refused;
  }
  if (path.endsWith('/accept')) {
    if (request.scenario === 'lost_race') return failure(403, 'not_offered_to_you', 'This handoff is no longer offered to you.');
    if (request.scenario === 'session_expired') return failure(409, 'session_expired', 'Your session expired. Set Ready again.');
    if (request.scenario === 'expired') return failure(409, 'conflict', 'The request conflicts with the current state.');
  }
  if (request.scenario === 'forbidden') return failure(403, 'forbidden', 'Your role cannot do this.');

  for (const candidate of routes) {
    if (candidate.method !== request.method) continue;
    const match = candidate.pattern.exec(path);
    if (!match) continue;
    const permissions = fixtureUsers[getFixtureUser()].permissions;
    // A scenario shows a state on purpose, whatever the role, so it skips the permission check.
    if (request.scenario === undefined && candidate.needs !== undefined && !permissions.includes(candidate.needs)) {
      return failure(403, 'forbidden', 'Your role cannot do this.');
    }
    const params = Object.fromEntries(candidate.names.map((name, index) => [name, decodeURIComponent(match[index + 1] ?? '')]));
    const body: unknown = request.body === undefined ? undefined : JSON.parse(request.body);
    return candidate.handle({ params, body, headers: request.headers, permissions, empty: request.scenario === 'empty', scenario: request.scenario, query });
  }
  return failure(404, 'not_found', 'There is no such route.');
}

export const fixtureTransport: Transport = async (request) => {
  if (request.scenario === 'hang') {
    // Never answers. Only an abort ends it, like a request to a stalled server.
    return new Promise<Response>((_, reject) => {
      if (request.signal.aborted) reject(new DOMException('Aborted', 'AbortError'));
      request.signal.addEventListener('abort', () => {
        reject(new DOMException('Aborted', 'AbortError'));
      });
    });
  }
  await wait(fixtureLatency(request.scenario === 'slow'), request.signal);
  return respond(handle(request));
};
