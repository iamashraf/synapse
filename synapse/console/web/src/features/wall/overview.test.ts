import { describe, expect, it } from 'vitest';
import { fixtureCalls } from '@/api/fixtures/data';
import type { CallSummary } from '@/api';
import { attentionText, did, gist, grouped, matches, raised, totals, trend, type WallRow } from './overview';

const quiet: WallRow = { agents: ['front_door'], person: false, mood: [], worst: {}, note: null, interventions: { coach: 0, flag: 0, lock: 0 }, score: null, summary: null, attention: [] };
const [base] = fixtureCalls;
if (base === undefined) throw new Error('no fixture');
const call = (over: Partial<CallSummary>, row: Partial<WallRow> = {}): CallSummary => ({ ...base, ...over, overview: { ...quiet, ...row } });

describe('wall row words', () => {
  it('words the mood trend: angry now while live, got angry once ended, calmed down, calm', () => {
    expect(trend(['calm', 'angry', 'angry'], true)).toEqual({ text: 'Angry now', tone: 'danger' });
    expect(trend(['calm', 'angry'], false)).toEqual({ text: 'Got angry', tone: 'danger' });
    expect(trend(['frustrated', 'calm'], true)).toEqual({ text: 'Calmed down', tone: 'verified' });
    expect(trend(['calm', 'frustrated'], true)?.text).toBe('Frustrated');
    expect(trend([], true)).toBeNull();
  });

  it('says why a row needs attention, counting an angry run', () => {
    expect(attentionText({ ...quiet, attention: ['angry', 'risk'], mood: ['calm', 'angry', 'distressed', 'angry'] })).toBe('Angry for 3 lines.');
    expect(attentionText({ ...quiet, attention: ['flag'] })).toBe('Flagged, nobody has opened it.');
    expect(attentionText(quiet)).toBeNull();
  });

  it('gists an ended call by its review, a live one by who has it plus the newest note, cut short', () => {
    const ended = call({ state: 'ended', endedReason: 'hangup' }, { summary: 'Lost card. Card frozen.' });
    expect(gist(ended, ended.overview as WallRow)).toBe('Lost card. Card frozen.');
    const live = call({ state: 'live' }, { agents: ['front_door', 'lost_card'], note: { watcher: 'sentiment', value: 'angry', reason: 'Says the agent keeps repeating itself. Raised voice.' } });
    expect(gist(live, live.overview as WallRow)).toBe('Lost card agent has the call. Says the agent keeps repeating itself.');
    const unreviewed = call({ state: 'ended', endedReason: 'hangup', channel: 'voice' });
    expect(gist(unreviewed, unreviewed.overview as WallRow)).toBe('Caller hung up.');
    const taken = call({ channel: 'chat' }, { person: true });
    expect(gist(taken, taken.overview as WallRow)).toBe('A colleague has the chat.');
  });

  it('shows only raised findings, worst per watcher, and what the system did with counts', () => {
    const row = { ...quiet, worst: { guard: { value: 'high' }, quality: { value: 'weak' } }, interventions: { coach: 2, flag: 1, lock: 0 }, person: true };
    expect(raised(row).map((r) => [r.text, r.tone])).toEqual([['High risk', 'danger'], ['Answer: Weak', 'warning']]);
    expect(did(row).map((d) => d.text)).toEqual(['Flagged', 'Coach note × 2', 'Passed to a person']);
    expect(raised(quiet)).toEqual([]);
  });

  it('does not raise a quality verdict that could not be checked', () => {
    const row = { ...quiet, worst: { quality: { value: 'unverifiable' } } };
    expect(raised(row)).toEqual([]);
  });
});

describe('wall list', () => {
  const calls = [
    call({ id: 'old-live', state: 'live', startedAt: '2026-11-13T13:00:00Z', line: 'main' }),
    call({ id: 'ended-flag', state: 'ended', startedAt: '2026-11-13T14:00:00Z', line: 'cards' }, { attention: ['flag'], score: 4, interventions: { coach: 1, flag: 1 } }),
    call({ id: 'new-live', state: 'live', startedAt: '2026-11-13T14:01:00Z', line: 'main' }, { agents: ['front_door', 'loans'], person: true }),
    call({ id: 'angry', state: 'live', startedAt: '2026-11-13T12:00:00Z', line: 'cards' }, { attention: ['angry'], score: null }),
    call({ id: 'ended-ok', state: 'ended', startedAt: '2026-11-13T14:02:00Z', line: 'main' }, { score: 3 }),
  ];

  it('puts needs attention first, then going fine; live first, then newest', () => {
    const g = grouped(calls);
    expect(g.attention.map((c) => c.id)).toEqual(['angry', 'ended-flag']);
    expect(g.fine.map((c) => c.id)).toEqual(['new-live', 'old-live', 'ended-ok']);
  });

  it('filters by state and line', () => {
    const ids = (state: Parameters<typeof matches>[1], line = 'all') => calls.filter((c) => matches(c, state, line)).map((c) => c.id);
    expect(ids('attention')).toEqual(['ended-flag', 'angry']);
    expect(ids('ended', 'main')).toEqual(['ended-ok']);
    expect(ids('live', 'cards')).toEqual(['angry']);
  });

  it('totals live calls, attention, handovers with a person, coach notes and the average score', () => {
    expect(totals(calls)).toEqual({ live: 3, attention: 2, handovers: 2, coach: 1, scored: 2, average: 3.5 });
  });
});
