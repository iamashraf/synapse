import { describe, expect, it } from 'vitest';
import { initialCallLive, ORPHAN_MS, parseCallLiveFrame, reduceCallLive, type CallLiveAction, type CallLiveState } from './callLive';

const frame = (name: string, data: unknown): CallLiveAction => {
  const parsed = parseCallLiveFrame(name, JSON.stringify(data));
  if (!parsed) throw new Error(`bad frame ${name}`);
  return parsed;
};
const run = (actions: CallLiveAction[], now = 0, from: CallLiveState = initialCallLive) => actions.reduce((s, a) => reduceCallLive(s, a, now), from);
const snapshot = (extra: Partial<Record<'transcript' | 'partials', unknown[]>> & { speaking?: object } = {}) =>
  frame('snapshot', { transcript: [{ at: 'a', who: 'caller', text: 'hi', seq: 1, truncated: false, final: true }], partials: [], speaking: {}, ...extra });
const partial = (rev: number, text: string, seg = 's1', who = 'agent') => frame('call.transcript_partial', { id: 'c1', at: 'b', who, seg, rev, text, held: false, channel: 'voice' });

describe('call live: parsing', () => {
  it('reads null seg and truncated as absent, and drops a bad frame instead of throwing', () => {
    expect(frame('call.transcript', { id: 'c1', at: 'a', who: 'agent', text: 'x', seq: 2, final: true, channel: 'voice', seg: null, truncated: null })).toMatchObject({ seq: 2 });
    expect(parseCallLiveFrame('call.transcript_partial', '{"who":"agent"}')).toBeUndefined();
    expect(parseCallLiveFrame('call.transcript', 'not json')).toBeUndefined();
    expect(parseCallLiveFrame('offer', '{}')).toBeUndefined();
    // the backend's exact snapshot row: no final key, flag/seq/truncated/seg present as null
    const s = run([frame('snapshot', { transcript: [{ at: 'a', who: 'agent', text: 'x', flag: null, seq: null, truncated: null, seg: null }], partials: [], speaking: {} })]);
    expect(s.turns).toEqual([{ at: 'a', who: 'agent', text: 'x' }]);
  });
});

describe('call live: client rules (spec 4.2)', () => {
  it('ignores every frame before the first snapshot', () => {
    expect(run([partial(1, 'I')]).partials).toEqual([]);
    expect(run([frame('call.transcript', { id: 'c1', at: 'a', who: 'agent', text: 'x', seq: 2, final: true, channel: 'voice' })]).turns).toBeUndefined();
  });

  it('keeps one partial per speaker, replaced whole, and drops a rev that is not newer', () => {
    const s = run([snapshot(), partial(1, 'I can'), partial(3, 'I can see'), partial(2, 'I can stale')]);
    expect(s.partials.map((p) => p.text)).toEqual(['I can see']);
    expect(run([partial(1, 'Hello', 's1', 'caller')], 0, s).partials.map((p) => p.who)).toEqual(['agent', 'caller']);
  });

  it('a final with the seg removes its partial in the same step, and a late partial for that seg is dropped', () => {
    const s = run([snapshot(), partial(1, 'I can see'), frame('call.transcript', { id: 'c1', at: 'b', who: 'agent', text: 'I can see it.', seq: 2, final: true, channel: 'voice', seg: 's1', truncated: true })]);
    expect(s.partials).toEqual([]);
    expect(s.turns?.at(-1)).toMatchObject({ text: 'I can see it.', truncated: true, seg: 's1' });
    expect(run([partial(9, 'late')], 0, s).partials).toEqual([]);
  });

  it('a snapshot replaces everything, leaves out a partial whose seg is final, and dedupes replayed finals by seq', () => {
    const s = run([snapshot({ transcript: [{ at: 'a', who: 'agent', text: 'done', seq: 4, truncated: false, final: true, seg: 's9' }], partials: [{ who: 'agent', seg: 's9', rev: 1, text: 'do', held: false }], speaking: { caller: true } })]);
    expect(s.partials).toEqual([]);
    expect(s.speaking).toEqual({ caller: true });
    const again = run([frame('call.transcript', { id: 'c1', at: 'a', who: 'agent', text: 'done', seq: 4, final: true, channel: 'voice' })], 0, s);
    expect(again.turns).toHaveLength(1);
  });

  it('marks an older line cut by who and seq', () => {
    const s = run([snapshot(), frame('call.transcript_cut', { id: 'c1', at: 'b', who: 'caller', seq: 1 })]);
    expect(s.turns?.[0]?.truncated).toBe(true);
  });

  it('drops a partial not updated for 10 s once speaking is off, never while speaking', () => {
    const s = run([snapshot(), frame('call.speaking', { id: 'c1', at: 'b', who: 'agent', on: true }), partial(1, 'I')], 0);
    expect(reduceCallLive(s, { type: 'tick' }, ORPHAN_MS + 1).partials).toHaveLength(1);
    const off = reduceCallLive(s, frame('call.speaking', { id: 'c1', at: 'c', who: 'agent', on: false }), 1);
    expect(reduceCallLive(off, { type: 'tick' }, ORPHAN_MS - 1).partials).toHaveLength(1);
    expect(reduceCallLive(off, { type: 'tick' }, ORPHAN_MS).partials).toHaveLength(0);
  });

  it('revoked clears the transcript; ended keeps the finals and clears the rest', () => {
    const s = run([snapshot(), partial(1, 'I')]);
    expect(run([frame('revoked', {})], 0, s)).toMatchObject({ status: 'revoked', turns: [], partials: [] });
    expect(run([frame('call.ended', { id: 'c1', at: 'z', reason: 'hangup' })], 0, s)).toMatchObject({ status: 'ended', partials: [], turns: [{ text: 'hi' }] });
  });
});
