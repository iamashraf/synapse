/**
 * In-browser fixtures for the answers screens: wire-shaped JSON, already masked. Scenario control for tests and dev tools.
 * Nothing here reaches a normal build (queries.ts is the only caller, behind the VITE_FIXTURES check).
 */
import { ApiError } from '@/api';
import { fixtureLatency, getFixtureUser } from '@/api/fixtures/control';
import { fixtureUsers } from '@/api/fixtures/data';
import { routeLayer } from '@/api/fixtures/layer';

type Scenario = 'ok' | 'empty' | 'error' | 'slow' | 'forbidden' | 'notWired' | 'reviewRateLimited' | 'reviewNotSaved' | 'reviewUnknown' | 'reviewForbidden';
export const fixtureControl: { scenario: Scenario } = { scenario: 'ok' };


const checks = { citation: 'pass', figures: 'pass', advice: 'pass', currency: 'pass' };
const day = '2026-11-17';
const row = (n: number, over: Record<string, unknown>) => ({
  answer_id: n.toString(16).padStart(32, 'a'), call_id: `call-${String(n)}`, created_at: `${day}T10:${String(60 - n).padStart(2, '0')}:00Z`, agent: 'products_loans',
  question: 'how much is a swift payment', status: 'cited', gate_score: 0.62, cited: ['fees-x#1'], tags: ['fees', 'payments'], review: null as { verdict: 'correct' | 'incorrect'; reviewed_at: string } | null,
  trace_id: 'ab'.repeat(16), spoken: 'A SWIFT payment costs fifteen pounds.', failures: [], checks,
  passages: [{ passage_id: 'fees-x#1', n: 1, document: 'Fees and charges', tags: ['fees'] }, { passage_id: 'fees-x#2', n: 2, document: 'Fees and charges', tags: null }],
  ...over,
});
const seed = () => [
  row(1, {}),
  row(2, { question: 'can I get a loan for my pin [number hidden]', status: 'refused_in_code', gate_score: 0.21, cited: [], failures: ['uncited'], checks: { ...checks, citation: 'fail' }, spoken: 'I cannot answer that from our documents.' }),
  row(3, { question: '<img src=x onerror=alert(1)> what is the overdraft rate', spoken: '<b>bold</b> The rate is stated in the document.', gate_score: null, review: { verdict: 'incorrect', reviewed_at: `${day}T09:00:00Z` }, tags: [] }),
  row(4, { status: 'unavailable', gate_score: null, cited: [], passages: [], review: { verdict: 'correct', reviewed_at: `${day}T09:30:00Z` } }),
];
let all = seed();
/** Bodies the review route accepted, for tests. */
export const reviewPosts: { verdict: string; note: string }[] = [];
export const resetAnswersFixtures = (): void => { fixtureControl.scenario = 'ok'; all = seed(); reviewPosts.length = 0; };
const summary = ({ answer_id, call_id, created_at, agent, question, status, gate_score, cited, tags, review }: ReturnType<typeof row>) =>
  ({ answer_id, call_id, created_at, agent, question, status, gate_score, cited, tags, review });

async function serve(signal: AbortSignal, make: () => unknown): Promise<unknown> {
  await new Promise((resolve) => setTimeout(resolve, fixtureLatency(fixtureControl.scenario === 'slow')));
  signal.throwIfAborted();
  const { scenario } = fixtureControl;
  if (scenario === 'error') throw new ApiError('http', 'fixture error', 500, 'internal', 'e-7f31c2');
  if (scenario === 'forbidden') throw new ApiError('http', 'fixture forbidden', 403, 'forbidden');
  if (scenario === 'notWired') throw new ApiError('http', 'fixture not wired', 503, 'not_configured');
  return JSON.parse(JSON.stringify(make())) as unknown;
}

/** Every wire answer the fixtures can give, for the masking test. */
export const allAnswersWire = (): unknown => [{ answers: all.map(summary) }, ...all];

/** The list rows as the route serves them, for tests. */
export const fixtureRows = ({ unreviewed }: { unreviewed: boolean }) => all.filter((a) => !unreviewed || a.review === null).map(summary);

const reviewFailures: Partial<Record<Scenario, [number, string, string]>> = {
  reviewRateLimited: [429, 'rate_limited', 'Too many reviews. Try again in a minute.'],
  reviewNotSaved: [503, 'dependency_down', 'The review was not saved. Nothing was changed.'],
  reviewUnknown: [503, 'outcome_unknown', 'The result is not known: the service did not answer in time. Check the answer before trying again.'],
  reviewForbidden: [403, 'forbidden', 'You cannot review answers.'],
};

export const answersLayer = routeLayer([
  { method: 'GET', path: /^\/api\/answers$/, make: (r) => serve(r.signal, () => {
    const only = new URL(r.url, 'http://x').searchParams.get('unreviewed') === 'true';
    return { answers: fixtureControl.scenario === 'empty' ? [] : all.filter((a) => !only || a.review === null).map(summary) };
  }) },
  { method: 'GET', path: /^\/api\/answers\/([^/]+)$/, make: (r, m) => serve(r.signal, () => {
    const found = all.find((a) => a.answer_id === decodeURIComponent(m[1] ?? ''));
    if (!found || fixtureControl.scenario === 'empty') throw new ApiError('http', 'not found', 404, 'not_found');
    return found;
  }) },
  { method: 'POST', path: /^\/api\/answers\/([^/]+)\/review$/, make: (r, m) => serve(r.signal, () => {
    const failure = reviewFailures[fixtureControl.scenario];
    if (failure) throw new ApiError('http', failure[2], failure[0], failure[1], 'e-7f31c2', undefined, failure[2]);
    if (!fixtureUsers[getFixtureUser()].permissions.includes('answer.review')) throw new ApiError('http', 'forbidden', 403, 'forbidden');
    const found = all.find((a) => a.answer_id === decodeURIComponent(m[1] ?? ''));
    if (!found) throw new ApiError('http', 'not found', 404, 'not_found');
    const body = JSON.parse(r.body ?? '{}') as { verdict: 'correct' | 'incorrect'; note: string };
    reviewPosts.push(body);   // the note goes nowhere else: no row, no response
    found.review = { verdict: body.verdict, reviewed_at: `${day}T11:00:00Z` };
    return { answer_id: found.answer_id, review: found.review };
  }) },
]);
