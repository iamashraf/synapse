import { describe, expect, it } from 'vitest';
import type { CallDetail } from '@/api';
import { parseCallDetail } from '@/api/schemas';
import { callExplainEndpoint, type CallExplain } from './explainQueries';
import { buildStory } from './story';
import { angryDetail, angryExplain } from '@/api/fixtures/story';
import detHours from './fixtures/det-hours.json?raw';
import detLoans from './fixtures/det-loans.json?raw';
import exHours from './fixtures/ex-hours.json?raw';
import exLoans from './fixtures/ex-loans.json?raw';

const detail = (raw: unknown): CallDetail => parseCallDetail(raw);
const explain = (raw: unknown): CallExplain => callExplainEndpoint.parse(raw);
const real = (det: string, ex: string) => buildStory(detail(JSON.parse(det)), explain(JSON.parse(ex)));
const angry = (ex: object = {}, det: object = {}) => buildStory(detail({ ...angryDetail, ...det }), explain({ ...angryExplain, ...ex }));
const count = (s: ReturnType<typeof buildStory>, key: string) => s.counts.find((c) => c.key === key);

describe('buildStory on recorded calls', () => {
  it('tells the opening hours call: greeting, handover with its reason, neutral reply, end, review', () => {
    const s = real(detHours, exHours);
    expect(s.steps.map((x) => x.title)).toEqual(['Greeting', 'Handover to General help', 'General help agent replied', 'Caller hung up', 'Review']);
    expect(s.steps[1]?.sentence).toContain('the caller needs something the first agent does not do');
    expect(s.steps[1]?.said.map((l) => l.who)).toEqual(['caller', 'agent']);
    const answer = s.steps[1]?.findings.find((f) => f.watcher === 'quality');
    expect(answer).toMatchObject({ value: 'Weak', raised: true });
    expect(answer?.rows).toContainEqual(['Tool transfer', 'withheld']);
    expect(s.gist).toMatch(/^Caller asked for branch opening hours/);
    expect(count(s, 'handovers')).toMatchObject({ value: '1', target: s.steps[1]?.key });
    expect(count(s, 'score')).toMatchObject({ value: '4 / 5', target: 'review' });
  });

  it('does not show an answer check on the greeting, which answers nothing', () => {
    const quality = (st: ReturnType<typeof buildStory>) => st.steps[0]?.findings.filter((f) => f.watcher === 'quality');
    const base = JSON.parse(exHours) as { turns: { seq: number | null }[]; signals?: object[] };
    const first = base.turns.find((t) => t.seq !== null)?.seq ?? 0;
    const withWeak = { ...base, signals: [...(base.signals ?? []), { seq: 99, at: null, name: 'quality', value: 'weak', turn: first, reason: 'r', by: null }] };
    expect(quality(buildStory(detail(JSON.parse(detHours)), explain(withWeak)))).toEqual([]);
  });

  it('reads an unverifiable answer check as neutral: not raised, never "all fine"', () => {
    const base = JSON.parse(exHours) as { turns: { seq: number | null; role?: string }[]; signals?: object[] };
    const s0 = real(detHours, exHours);
    const turn = s0.steps.flatMap((x) => x.findings).find((f) => f.watcher === 'quality')?.line ?? 0;
    const s = buildStory(detail(JSON.parse(detHours)), explain({ ...base, signals: [...(base.signals ?? []).filter((x) => (x as { name?: string }).name !== 'quality'), { seq: 98, at: null, name: 'quality', value: 'unverifiable', turn, reason: 'No tool result to judge against', by: null }] }));
    const f = s.steps.flatMap((x) => x.findings).find((x) => x.watcher === 'quality');
    expect(f).toMatchObject({ value: 'Could not be checked', raised: false, tone: null, known: false, ran: true });
  });

  it('names the document answered from, and says when nothing good enough was found', () => {
    const s = real(detLoans, exLoans);
    expect(s.steps.map((x) => x.title)).toEqual(['Greeting', 'Handover to Products loans', 'Answered from Personal Loan', 'Document search', 'Customer ended the chat', 'Review']);
    expect(s.steps[3]?.sentence).toContain('found nothing good enough');
    expect(count(s, 'score')?.value).toBe('1 / 5');
  });

  it('renders an older payload with no signals: guard and mood show as checked, result not recorded', () => {
    const s = real(detLoans, exLoans);
    const mood = s.steps[1]?.findings.find((f) => f.watcher === 'sentiment');
    expect(mood).toMatchObject({ value: 'Checked', raised: false });
    expect(s.steps[1]?.mood).toBeNull();
    expect(count(s, 'checks')?.value).toBe('1 of 3'); // only the stored answer checks count
  });
});

describe('buildStory on an angry call', () => {
  it('titles by precedence and applies pills only for what call-state did', () => {
    const s = angry();
    expect(s.steps.map((x) => x.title)).toEqual(['Greeting', 'Caller is angry', 'Risky request', 'Flagged for a person', 'Caller hung up', 'Review']);
    expect(s.steps[1]?.acts.filter((a) => a.pill !== null).map((a) => a.pill)).toEqual(['Coach note']);
    expect(s.steps[1]?.mood).toBe('angry');
    expect(count(s, 'coach')).toMatchObject({ value: '1', target: s.steps[1]?.key });
    expect(count(s, 'flags')).toMatchObject({ value: '1', target: s.steps[3]?.key });
  });

  it('shows a supervisor "none" as a quiet line and a score-only proposal as not sent', () => {
    const s = angry();
    expect(s.steps[2]?.acts).toContainEqual(expect.objectContaining({ title: 'Coach not needed: A refusal is enough here.', quiet: true, pill: null }));
    expect(s.steps[3]?.acts).toContainEqual(expect.objectContaining({ title: 'Coach note proposed, not sent', pill: null }));
  });

  it('shows the newest signal and keeps the history', () => {
    const risk = angry().steps[2]?.findings.find((f) => f.watcher === 'guard');
    expect(risk).toMatchObject({ value: 'Medium risk', raised: true });
    expect(risk?.history.map((h) => h.value)).toEqual(['No risk', 'Medium risk']);
  });

  it('keeps a step sentence short: the watcher reason gets its first words only, the finding keeps it whole', () => {
    const long = 'The caller has repeated the same demand four times and is now shouting about the bank. They also threatened to leave.';
    const s = angry({ signals: [{ seq: 1, at: null, name: 'sentiment', value: 'angry', turn: 2, reason: long, by: null }] });
    expect(s.steps[1]?.sentence).toBe('The caller sounds angry. The caller has repeated the same demand four times and is now…');
    expect(s.steps[1]?.findings.find((f) => f.watcher === 'sentiment')?.reason).toBe(long);
  });

  it('keeps what happened after the last reply on the end step', () => {
    const end = angry().steps[4];
    expect(end?.acts.map((a) => a.title)).toContain('Freeze card was refused');
    expect(end?.said.map((l) => l.text)).toContain('Forget it.');
    expect(end?.sentence).toBe('Caller hung up. Call length 1 min 58 s.');
  });

  it('places a signal for an unanswered line on the next reply and an intervention by its time', () => {
    const s = angry({
      signals: [{ seq: 1, at: null, name: 'sentiment', value: 'distressed', turn: 4, reason: 'x', by: null }],
      interventions: [
        { kind: 'lock', code: null, source: 'observer', turn: null, at: '2026-12-09T10:00:45Z' },
        { kind: 'coach', code: null, source: 'observer', turn: 2, at: null },
      ],
    });
    expect(s.steps[2]?.findings.some((f) => f.value === 'Distressed')).toBe(true); // line 4 is heard by reply 5
    expect(s.steps[2]?.title).toBe('Call locked');
    expect(s.steps[1]?.acts.map((a) => a.pill)).toContain('Coach note');
  });

  it('while live: no end or review step, the gist is the newest sentence, live words win', () => {
    const live = { ...angryDetail, state: 'live', ended_reason: null, ended_at: null };
    const s = buildStory(detail(live), explain({ ...angryExplain, review: undefined }), [{ at: null, who: 'agent', text: 'Live words.', seq: 7 }]);
    expect(s.steps).toHaveLength(4);
    expect(s.gist).toBe(s.steps[3]?.sentence);
    expect(s.steps[3]?.said.find((l) => l.who === 'agent')?.text).toBe('Live words.');
    expect(count(s, 'score')).toMatchObject({ value: '-', target: null });
  });

  it('counts a person who took the call as a handover and titles its step', () => {
    const base = JSON.parse(exHours) as { turns: { seq: number | null; decisions: object[] }[] };
    const accept = { at: '2026-12-09T02:27:40Z', action: 'staff.escalation_accept', outcome: 'ok', reason: 'escalation offer accepted', rules: [], step: null, policy_sha256: null, by: 'agent-0002', by_kind: 'person' };
    const turns = base.turns.map((t) => (t.seq === 3 ? { ...t, decisions: [...t.decisions, accept] } : t));
    const s = buildStory(detail(JSON.parse(detHours)), explain({ ...base, turns }));
    expect(s.steps[2]?.title).toBe('Handover to a person');
    expect(s.steps[2]?.acts.map((a) => a.pill)).toContain('Handed over');
    expect(count(s, 'handovers')).toMatchObject({ value: '2', target: s.steps[1]?.key });
  });

  it('uses the last step sentence when the review did not run', () => {
    const s = angry({ review: { status: 'off' } });
    expect(s.gist).toBe('Caller hung up. Call length 1 min 58 s.');
    expect(s.steps.at(-1)?.title).toBe('Review');
  });
});
