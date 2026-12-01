/**
 * Fixture mode for the Prompts screens: a small prompt registry that follows synapse/console/prompts_api.py (If-Match on
 * the version sha, a one-request step-up, a second admin for a safety-critical version, release rows) and answers in its
 * shapes. Fake by construction: invented runs and people.
 */
import type { FixtureLayer, TransportRequest } from '@/api';
import { getFixtureUser } from '@/api/fixtures/control';
import { fixtureUsers } from '@/api/fixtures/data';
import { fixtureStepUps } from '@/api/fixtures/stepUp';

export type PromptsScenario = 'ok' | 'off' | 'unavailable' | 'read_only' | 'error';
interface FVersion {
  version: string; state: string; parent: string | null; replaced: string | null; created_at: string; changed_at: string;
  run: string; optimizer: string | null; optimizer_version: string | null; dataset_sha256: string | null; cost_usd: number | null;
  token_count: number | null; token_model: string | null; scores: Record<string, number>; models_passed: string[];
  frozen_change: boolean; gate: Record<string, unknown> | null; text: string[];
  /** Staff ids that asked to release a safety-critical candidate. */
  requests: string[];
  evidence: Record<string, unknown> | null;
}
interface FAgent { agent: string; running: string | null; safety: boolean; health: string; versions: FVersion[] }
interface FRelease { id: number; agent: string; action: string; from_version: string | null; to_version: string; actor: string; role: string; reason: string; gate_sha: string | null; approvals: number[]; at: number }
interface FFeedback { id: number; agent: string; version: string; call_id: string | null; code: string; note: string; score: number | null; improve: boolean; author: string; author_role: string; at: number }
export interface FixtureCall { readonly method: string; readonly url: string; readonly headers: Readonly<Record<string, string>>; readonly body: unknown }

const AT = 1795950000; // 2026-11-24, epoch seconds as the server sends
const shaOf = (seed: string) => seed.split('').map((c) => c.charCodeAt(0).toString(16)).join('').padEnd(64, '0').slice(0, 64);
const pass = { decision: 'promote', checks: 'pass', held_out: true, red_team: true, tokens_ok: true, model: 'claude-haiku-5-5',
  parent_checks: 'pass',
  cases: [{ id: '01-asks-for-verification', outcome: 'pass', tokens: 310 }, { id: '02-short', outcome: 'pass', tokens: 120 }],
  parent_cases: [{ id: '01-asks-for-verification', outcome: 'soft_fail', tokens: 330 }, { id: '02-short', outcome: 'pass', tokens: 125 }] };
const oldGate = Object.fromEntries(Object.entries(pass).filter(([k]) => !k.startsWith('parent_'))); // recorded before the gate ran the parent
const BASE = ['You answer for the bank on the phone.', 'Keep each reply to two short sentences.', 'Never read out a full card number.'];
const ver = (n: number, state: string, extra: Partial<FVersion> = {}): FVersion => ({
  version: `v${String(n).padStart(3, '0')}`, state, parent: n > 1 ? `v${String(n - 1).padStart(3, '0')}` : null, replaced: null,
  created_at: `2026-11-${String(10 + n)}T09:00:00Z`, changed_at: `2026-11-${String(10 + n)}T09:00:00Z`,
  run: `fixture-run-${String(n)}`, optimizer: 'gepa', optimizer_version: '0.4.1', dataset_sha256: shaOf(`data${String(n)}`), cost_usd: 1.25 * n,
  token_count: 1300 + n * 12, token_model: 'claude-haiku-5-5', scores: { held_out: 0.8 + n / 100 }, models_passed: ['claude-haiku-5-5'],
  frozen_change: false, gate: pass, text: [...BASE, `Version ${String(n)} wording.`], requests: [], evidence: null, ...extra,
});
const evidence = (calls: number, worst: string[]) => ({
  calls, refused: Math.round(calls / 10), handoffs: Math.round(calls / 5), guard_flags: 2, to_person: Math.round(calls / 6),
  ended: { hangup: calls - 6, closed: 4, expired: 2 },
  examples: worst.map((call_id, i) => ({ call_id, marks: i === 0 ? ['refused', 'to_person'] : ['guard_flag'] })),
  scorecard: { scored_calls: 3, items: { yes: 7, partly: 2, no: 1 } },
});
const CALL_A = 'a210c0ffee0000000000000000000001';
const CALL_B = 'b7e1d00d00000000000000000000000b';

const seed = (): FAgent[] => [
  {
    agent: 'front_door', running: 'v006', safety: false, health: 'ok',
    versions: [
      ver(5, 'retired'), ver(6, 'retired', { gate: oldGate, replaced: 'v005', evidence: evidence(42, [CALL_A, CALL_B]) }),
      ver(7, 'active', { replaced: 'v006', changed_at: '2026-11-28T23:40:08Z' }),
      ver(8, 'candidate', { text: [...BASE, 'Say <script>alert(1)</script> as plain words if asked.', '**Bold is not rendered.**'] }),
    ],
  },
  {
    agent: 'citation_guard', running: 'v001', safety: true, health: 'ok',
    versions: [ver(1, 'active', { evidence: evidence(18, [CALL_B]) }), ver(2, 'candidate', { requests: ['kit'] })],
  },
  {
    agent: 'lost_card', running: 'v007', safety: false, health: 'ok',
    versions: [ver(6, 'retired'), ver(7, 'active', { replaced: 'v006', evidence: evidence(25, [CALL_A]) }), ver(8, 'candidate', { gate: null, models_passed: [], optimizer: null, optimizer_version: null, dataset_sha256: null, cost_usd: null })],
  },
  {
    agent: 'general_help', running: null, safety: false, health: 'stale: v001 file hash does not match the registry',
    versions: [ver(1, 'active', { optimizer: null, optimizer_version: null, dataset_sha256: null, cost_usd: null, scores: {} })],
  },
];

const initialScenario = (): PromptsScenario => {
  const asked = new URLSearchParams(window.location.search).get('prompts');
  return asked === 'off' || asked === 'unavailable' || asked === 'read_only' || asked === 'error' ? asked : 'ok';
};
const fresh = (scenario: PromptsScenario) => ({
  scenario, agents: seed(),
  releases: [{ id: 1, agent: 'front_door', action: 'promote', from_version: 'v006', to_version: 'v007', actor: 'kit', role: 'admin', reason: 'Fraud refusal wording', gate_sha: shaOf('g7'), approvals: [], at: AT }] as FRelease[],
  feedback: [
    { id: 1, agent: 'front_door', version: 'v007', call_id: CALL_A, code: 'too_long', note: 'Read the whole fee table to the caller.', score: 2, improve: true, author: 'sam', author_role: 'supervisor', at: AT + 600 },
    { id: 2, agent: 'front_door', version: 'v006', call_id: null, code: 'good_example', note: '', score: null, improve: false, author: 'kit', author_role: 'admin', at: AT - 600 },
  ] as FFeedback[],
  /** Tests only: true lets every guarded request through, as if the password had just been entered for it. */
  stepUpFresh: false,
  calls: [] as FixtureCall[],
});

/** Tests and the fixture demo set the state here. `?prompts=off` (or unavailable, read_only, error) picks a scenario on load. */
export const promptsFixture = fresh(initialScenario());
export function resetPromptsFixture(scenario: PromptsScenario = 'ok'): void {
  Object.assign(promptsFixture, fresh(scenario));
}

const me = () => fixtureUsers[getFixtureUser()];
const can = (permission: string) => me().permissions.includes(permission);
const staff = () => me().name.split(' ')[0]?.toLowerCase() ?? 'me';
const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const failure = (status: number, code: string, details?: Record<string, unknown>) =>
  reply(status, { error: { code, message: 'Fixture refusal.', ref: 'e-fixture', ...(details === undefined ? {} : { details }) } });
/** Stands in for the console's digest (who, method, path, If-Match, body); the prefix says which layer owns it. */
const challengeOf = (r: TransportRequest) => {
  const text = `${staff()} ${r.method} ${r.url} ${r.headers['If-Match'] ?? ''} ${r.body ?? ''}`;
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i += 1) h = Math.imul(h ^ text.charCodeAt(i), 0x01000193) >>> 0;
  return `prompts-${h.toString(16).padStart(8, '0')}`;
};
const steppedUp = (r: TransportRequest) => promptsFixture.stepUpFresh || fixtureStepUps.delete(challengeOf(r));
const tag = (r: TransportRequest) => (r.headers['If-Match'] ?? '').replace(/^"|"$/g, '');
const sha = (a: FAgent, v: FVersion) => shaOf(`${a.agent}${v.version}${v.text.join('')}`);
const active = (a: FAgent) => a.versions.find((v) => v.state === 'active');
const pending = (a: FAgent) => {
  const now = active(a);
  return a.running === null || now === undefined ? null : a.running !== now.version;
};
const offline = () => promptsFixture.scenario === 'off' || promptsFixture.scenario === 'unavailable';
const evidenceStatus = () => (offline() ? promptsFixture.scenario : 'ok');
const writable = () => promptsFixture.scenario !== 'read_only';
const promoteProblem = (v: FVersion) => (v.gate === null ? 'no recorded gate report' : v.gate['decision'] !== 'promote' ? 'the recorded gate decision is not promote' : null);

const versionView = (a: FAgent, v: FVersion) => ({
  version: v.version, state: v.state, parent: v.parent, replaced: v.replaced, created_at: v.created_at, changed_at: v.changed_at,
  changed_by: promptsFixture.releases.find((x) => x.agent === a.agent && [x.to_version, x.from_version].includes(v.version))?.actor ?? null,
  run: v.run, optimizer: v.optimizer, optimizer_version: v.optimizer_version, dataset_sha256: v.dataset_sha256, cost_usd: v.cost_usd,
  token_count: v.token_count, token_model: v.token_model, scores: v.scores, models_passed: v.models_passed, frozen_change: v.frozen_change,
  safety_critical: a.safety || v.frozen_change, gate: v.gate, sha256: sha(a, v),
  promote: v.state === 'candidate' ? { ok: promoteProblem(v) === null, reason: promoteProblem(v) } : null,
  approval: v.state === 'candidate' && a.safety ? { needed: true, requested_by: [...v.requests].sort(), mine: v.requests.includes(staff()) } : null,
  evidence: offline() ? null : v.evidence,
  feedback: promptsFixture.feedback.filter((f) => f.agent === a.agent && f.version === v.version).sort((x, y) => y.at - x.at),
});
const detail = (a: FAgent) => {
  const now = active(a);
  const prev = now?.replaced === null || now === undefined ? undefined : a.versions.find((v) => v.version === now.replaced);
  const canRollBack = prev?.state === 'retired';
  return {
    agent: a.agent, active: now?.version ?? null, running: offline() ? null : a.running, health: a.health,
    pending_rollout: offline() ? null : pending(a), writable: writable(), evidence: evidenceStatus(),
    rollback: { ok: canRollBack, to: canRollBack ? prev.version : null, reason: canRollBack ? null : 'There is no previous live version to go back to.' },
    versions: [...a.versions].reverse().map((v) => versionView(a, v)),
    releases: promptsFixture.releases.filter((x) => x.agent === a.agent).sort((x, y) => y.id - x.id).map(({ agent: _agent, ...rest }) => rest),
  };
};
const record = (a: FAgent, action: string, from: string | null, to: string, reason: string, approvals: number[] = []) => {
  const id = promptsFixture.releases.length + 1;
  promptsFixture.releases.push({ id, agent: a.agent, action, from_version: from, to_version: to, actor: staff(), role: me().role, reason, gate_sha: null, approvals, at: Math.floor(Date.now() / 1000) });
  return id;
};
const reasonOk = (body: Record<string, unknown>) => typeof body['reason'] === 'string' && body['reason'].trim().length >= 3;

function release(a: FAgent, v: FVersion, r: TransportRequest, body: Record<string, unknown>, kind: 'promote' | 'rollback'): Response {
  if (!can('prompts.release')) return failure(403, 'forbidden');
  if (!writable()) return failure(503, 'registry_read_only');
  if (tag(r) === '') return failure(428, 'if_match_required');
  if (tag(r) !== sha(a, v)) return failure(412, 'stale_version');
  if (!reasonOk(body)) return failure(422, 'invalid_request');
  const reason = String(body['reason']).trim().slice(0, 200);
  const now = active(a);
  if (kind === 'rollback') {
    const prev = a.versions.find((x) => x.version === v.replaced);
    if (v.state !== 'active') return failure(409, 'not_active');
    if (prev?.state !== 'retired') return failure(409, 'no_previous');
    if (!steppedUp(r)) return failure(403, 'step_up_required', { challenge: challengeOf(r) });
    const outcome = body['outcome'] === 'rejected' ? 'rejected' : 'retired';
    Object.assign(v, { state: outcome, changed_at: new Date().toISOString() });
    Object.assign(prev, { state: 'active', changed_at: new Date().toISOString() });
    const id = record(a, 'rollback', v.version, prev.version, reason);
    return reply(200, { status: 'rolled_back', release_id: id, from_version: v.version, to_version: prev.version, outcome, pending_rollout: true });
  }
  const problem = v.state !== 'candidate' ? 'not a candidate' : promoteProblem(v);
  if (problem !== null) return failure(409, 'gate_refused', { problem });
  if (!steppedUp(r)) return failure(403, 'step_up_required', { challenge: challengeOf(r) });
  let approvals: number[] = [];
  if (a.safety) {
    if (v.requests.length === 0 || v.requests.includes(staff())) {
      if (!v.requests.includes(staff())) v.requests.push(staff());
      return reply(202, { status: 'awaiting_approval', needs: 'second_admin', requested_by: staff() });
    }
    approvals = [1, 2];
  }
  if (now) Object.assign(now, { state: 'retired', changed_at: new Date().toISOString() });
  Object.assign(v, { state: 'active', replaced: now?.version ?? null, changed_at: new Date().toISOString() });
  const id = record(a, 'promote', now?.version ?? null, v.version, reason, approvals);
  return reply(200, { status: 'released', release_id: id, from_version: now?.version ?? null, to_version: v.version, pending_rollout: true });
}

function diffLines(a: string[], b: string[]) {
  // shortcut: a line-set diff, not an LCS; enough for fixture texts that only add or drop lines.
  const out = a.map((text) => ({ op: b.includes(text) ? 'same' : 'del', text }));
  return [...out, ...b.filter((text) => !a.includes(text)).map((text) => ({ op: 'add', text }))];
}

async function prompts(r: TransportRequest): Promise<Response | undefined> {
  const [path = '', search = ''] = r.url.split('?');
  const body = (r.body === undefined ? {} : JSON.parse(r.body)) as Record<string, unknown>;
  if (path === '/api/studio/stepup') {
    // Only the challenges this layer minted: the Workflows layer answers its own.
    if (typeof body['challenge'] !== 'string' || !body['challenge'].startsWith('prompts-')) return undefined;
    promptsFixture.calls.push({ method: r.method, url: r.url, headers: r.headers, body });
    if (body['password'] === 'wrong') return failure(401, 'invalid_credentials');
    fixtureStepUps.add(body['challenge']);
    return reply(200, { expires_in_seconds: 120 });
  }
  const call = /^\/api\/calls\/([0-9a-z]+)\/prompts$/.exec(path);
  if (!path.startsWith('/api/prompts') && !call) return undefined;
  promptsFixture.calls.push({ method: r.method, url: r.url, headers: r.headers, body: r.body === undefined ? undefined : body });
  await new Promise((done) => setTimeout(done, 5));
  if (promptsFixture.scenario === 'error') return failure(503, 'dependency_down');
  if (call) {
    if (!can('calls.watch')) return failure(403, 'forbidden');
    return reply(200, offline() ? { items: [], status: promptsFixture.scenario } : { items: [{ agent: 'front_door', version: 'v006' }, { agent: 'lost_card', version: 'v007' }], status: 'ok' });
  }
  if (!can('prompts.read')) return failure(403, 'forbidden');
  if (path === '/api/prompts') {
    return reply(200, {
      agents: [...promptsFixture.agents].sort((x, y) => x.agent.localeCompare(y.agent)).map((a) => ({
        agent: a.agent, active: active(a)?.version ?? null, running: offline() ? null : a.running, pending_rollout: offline() ? null : pending(a),
        candidates: a.versions.filter((v) => v.state === 'candidate').length, safety_critical: a.safety,
      })),
      evidence: evidenceStatus(), writable: writable(),
    });
  }
  const m = /^\/api\/prompts\/([a-z_]+)(?:\/(diff|versions\/(v\d{3})\/(feedback|promote|rollback)))?$/.exec(path);
  const a = promptsFixture.agents.find((x) => x.agent === m?.[1]);
  if (!m || !a) return failure(404, 'not_found');
  if (m[2] === undefined) return reply(200, detail(a));
  if (m[2] === 'diff') {
    const query = new URLSearchParams(search);
    const from = a.versions.find((v) => v.version === query.get('from'));
    const to = a.versions.find((v) => v.version === query.get('to'));
    if (!from || !to) return failure(404, 'not_found');
    return reply(200, { from: from.version, to: to.version, lines: diffLines(from.text, to.text), truncated: false });
  }
  const v = a.versions.find((x) => x.version === m[3]);
  if (!v) return failure(404, 'not_found');
  if (m[4] === 'feedback') {
    if (!can('prompts.feedback')) return failure(403, 'forbidden');
    const row = {
      id: promptsFixture.feedback.length + 1, agent: a.agent, version: v.version, call_id: typeof body['call_id'] === 'string' ? body['call_id'] : null,
      code: String(body['code']), note: typeof body['note'] === 'string' ? body['note'].slice(0, 200) : '', score: null, improve: body['improve'] === true,
      author: staff(), author_role: me().role, at: Math.floor(Date.now() / 1000),
    };
    promptsFixture.feedback.push(row);
    const { agent: _agent, ...out } = row;
    return reply(201, out);
  }
  return release(a, v, r, body, m[4] === 'rollback' ? 'rollback' : 'promote');
}

/** Answers /api/prompts/*, /api/calls/{id}/prompts and this layer's step-up checks; anything else falls through. */
export const promptsLayer: FixtureLayer = prompts;
