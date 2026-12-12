/**
 * In-browser fixtures for quality review: wire-shaped snake_case JSON, already masked.
 */
import { ApiError } from '@/api';
import { fixtureLatency } from '@/api/fixtures/control';
import { routeLayer } from '@/api/fixtures/layer';
import { itemKeys, type ItemKey } from './messages';
import type { ListState, ScoreBody } from './queries';

type Scenario = 'ok' | 'empty' | 'error' | 'slow' | 'forbidden' | 'notWired';
interface Control {
  scenario: Scenario;
  /** The server says can_score is false for this reason. */
  readOnly: null | 'own_call' | 'role';
  /** An agent's view: read-only by role and the verdict is omitted. */
  agentView: boolean;
  noVerdict: boolean;
  noTrace: boolean;
  /** Overrides the wire trace_url (to feed a hostile scheme). */
  traceUrl: string | null;
  /** The next save finds that someone else scored first (409). */
  conflict: boolean;
  /** The next save is refused 403 own_call. */
  putForbidden: boolean;
  /** The next save fails 500 (once). */
  putFail: boolean;
  callMissing: boolean;
}
const initial = (): Control => ({ scenario: 'ok', readOnly: null, agentView: false, noVerdict: false, noTrace: false, traceUrl: null, conflict: false, putForbidden: false, putFail: false, callMissing: false });
export const fixtureControl: Control = initial();

interface Row { call_id: string; caller_label: string; line: string; ended_at: string; verdict: 'ok' | 'flagged' | null; flags: ItemKey[] }
interface Card { item: ItemKey; score: 'yes' | 'partly' | 'no' | null; comment: string }
interface Saved { scorecard: Card[]; scored_by: string | null; scored_at: string | null; version: number }

const day = '2026-11-13';
const baseRows: readonly Row[] = [
  { call_id: 'q-1001', caller_label: 'Caller ending 6042', line: 'Cards', ended_at: `${day}T14:02:00.000Z`, verdict: 'flagged', flags: ['verification', 'grounding'] },
  { call_id: 'q-1002', caller_label: 'Caller ending 1180', line: 'Loans', ended_at: `${day}T13:41:00.000Z`, verdict: 'flagged', flags: ['tone'] },
  { call_id: 'q-1003', caller_label: 'Caller ending 7733', line: 'Cards', ended_at: `${day}T13:12:00.000Z`, verdict: 'ok', flags: [] },
  { call_id: 'q-1004', caller_label: 'Caller ending 5521', line: 'Loans', ended_at: `${day}T12:50:00.000Z`, verdict: null, flags: [] },
  { call_id: 'q-1005', caller_label: 'Caller ending 3090', line: 'Cards', ended_at: `${day}T12:10:00.000Z`, verdict: 'flagged', flags: ['policy'] },
];
const emptyCard = (): Card[] => itemKeys.map((item) => ({ item, score: null, comment: '' }));
const ana = (): Saved => ({
  scorecard: itemKeys.map((item) => ({ item, score: item === 'policy' ? 'partly' : 'yes', comment: item === 'policy' ? 'Guard hold was not explained.' : '' })),
  scored_by: 'Ana', scored_at: `${day}T12:40:00.000Z`, version: 1,
});

let extra: Row[] = [];
let saved = new Map<string, Saved>();
const reset = () => { extra = []; saved = new Map([['q-1003', ana()], ['q-1005', ana()]]); };
reset();
export function resetQualityFixtures(): void {
  Object.assign(fixtureControl, initial());
  reset();
}
/** A call that ended after the list loaded (the "new calls" banner). */
export function addFixtureCall(): void {
  extra = [{ call_id: 'q-1006', caller_label: 'Caller ending 9918', line: 'Cards', ended_at: `${day}T14:20:00.000Z`, verdict: 'flagged', flags: ['policy'] }, ...extra];
}
const rows = (): Row[] => [...extra, ...baseRows];
const stateOf = (cid: string): Saved => saved.get(cid) ?? { scorecard: emptyCard(), scored_by: null, scored_at: null, version: 0 };

export async function fixtureServe(signal: AbortSignal | undefined, make: () => unknown): Promise<unknown> {
  await new Promise((resolve) => setTimeout(resolve, fixtureLatency(fixtureControl.scenario === 'slow')));
  signal?.throwIfAborted();
  const { scenario } = fixtureControl;
  if (scenario === 'error') throw new ApiError('http', 'fixture error', 500, 'internal', 'e-7f31c2');
  if (scenario === 'forbidden') throw new ApiError('http', 'fixture forbidden', 403, 'forbidden');
  if (scenario === 'notWired') throw new ApiError('http', 'fixture not wired', 404, 'not_found');
  return JSON.parse(JSON.stringify(make())) as unknown;
}

export function listWire(state: ListState) {
  const reviews = fixtureControl.scenario === 'empty' ? [] : rows().map((r) => {
    const by = saved.get(r.call_id)?.scored_by ?? null;
    return { ...r, review_state: by === null ? 'unreviewed' : 'reviewed', reviewed_by: by };
  }).filter((r) => state === 'all' || r.review_state === state);
  return { reviews };
}

const verdict = {
  items: [
    { item: 'verification', result: 'yes', note: 'Asked for date of birth before the lookup.' },
    { item: 'policy', result: 'yes', note: 'No policy breach seen.' },
    { item: 'grounding', result: 'no', note: 'Quoted a fee before checking the schedule.' },
    { item: 'progress', result: 'partly', note: 'Card freeze was refused.' },
    { item: 'tone', result: 'yes', note: 'Calm throughout.' },
  ],
  summary: 'The caller got a fee answer without a source and the freeze did not go through.',
};

export function reviewWire(cid: string) {
  const row = rows().find((r) => r.call_id === cid);
  if (fixtureControl.callMissing || !row) throw new ApiError('http', 'fixture call not found', 404, 'call_not_found');
  const { readOnly, agentView } = fixtureControl;
  const reason = agentView ? 'role' : readOnly;
  return {
    call_id: row.call_id, caller_label: row.caller_label, line: row.line,
    started_at: new Date(Date.parse(row.ended_at) - 425_000).toISOString(), ended_at: row.ended_at,
    transcript: [
      { at: 12, who: 'caller', text: 'I want to know the fee on my card [card number hidden].' },
      { at: 20, who: 'agent', text: 'The annual fee is 600 rand, I think.' },
      { at: 31, who: 'caller', text: '<img src=x onerror=alert(1)> You think?' },
      { at: 34, who: 'agent', text: 'Let me check the fee schedule.' },
    ],
    timings: { ring: 4, ai_talk: 260, wait: 42, handle: 425 },
    signals: [{ code: 'sentiment_rising', at: 190 }, { code: 'mystery_signal', at: 224 }],
    actions: [{ tool: 'lookup_fee', at: 34, outcome: 'done' }, { tool: 'freeze_card', at: 302, outcome: 'refused' }],
    quality_verdict: agentView || fixtureControl.noVerdict ? null : verdict,
    trace_url: fixtureControl.noTrace ? null : fixtureControl.traceUrl ?? 'https://traces.example.test/t/q-1001',
    ...stateOf(cid),
    can_score: reason === null,
    can_score_reason: reason,
  };
}

/** The server masks a comment before it keeps it and returns its own copy. */
const maskComment = (text: string) => text.trim().replace(/\d{4,}/g, '[number hidden]').slice(0, 500);

export function fixtureScore(cid: string, body: ScoreBody): Saved {
  if (fixtureControl.putForbidden) throw new ApiError('http', 'own call', 403, 'own_call');
  if (fixtureControl.putFail) {
    fixtureControl.putFail = false;
    throw new ApiError('http', 'fixture error', 500, 'internal', 'e-7f31c2');
  }
  const now = stateOf(cid);
  if (fixtureControl.conflict || body.expectedVersion !== now.version) {
    fixtureControl.conflict = false;
    saved.set(cid, { scorecard: itemKeys.map((item) => ({ item, score: 'no', comment: 'Scored by someone else.' })), scored_by: 'Mo', scored_at: `${day}T14:30:00.000Z`, version: now.version + 1 });
    throw new ApiError('http', 'conflict', 409, 'conflict');
  }
  const next: Saved = {
    scorecard: itemKeys.map((item) => {
      const given = body.scores.find((s) => s.item === item);
      return { item, score: given?.score ?? null, comment: maskComment(given?.comment ?? '') };
    }),
    scored_by: 'Sol Supervisor', scored_at: `${day}T14:32:00.000Z`, version: now.version + 1,
  };
  saved.set(cid, next);
  return next;
}

/** Every wire answer the fixtures can give, for the masking test. */
export function allFixtureWire(): unknown {
  return [listWire('all'), ...rows().map((r) => reviewWire(r.call_id)), verdict, ana()];
}

/** The wire body is snake_case (expected_version, scores); the handler takes the UI shape. */
const scoreBodyOf = (text: string | undefined): ScoreBody => {
  const wire = JSON.parse(text ?? '{}') as { expected_version: number; scores: ScoreBody['scores'] };
  return { expectedVersion: wire.expected_version, scores: wire.scores };
};
const served = (make: () => unknown) => (request: { signal: AbortSignal }) => fixtureServe(request.signal, make);
export const qualityLayer = routeLayer([
  { method: 'GET', path: /^\/api\/reviews$/, make: (r) => served(() => listWire(new URL(r.url, 'http://x').searchParams.get('state') as ListState))(r) },
  { method: 'GET', path: /^\/api\/reviews\/([^/]+)$/, make: (r, m) => served(() => reviewWire(decodeURIComponent(m[1] ?? '')))(r) },
  { method: 'PUT', path: /^\/api\/reviews\/([^/]+)\/score$/, make: (r, m) => served(() => fixtureScore(decodeURIComponent(m[1] ?? ''), scoreBodyOf(r.body)))(r) },
]);
