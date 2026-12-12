import type { QueryClient } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiQuery, endpoints, setTransport } from '@/api';
import { callList, fixtureCallDetails, fixtureCalls, wireCallDetail } from '@/api/fixtures/data';
import { testQueryClient } from '@/test/helpers';
import { applyLiveEvent } from './cache';
import { parseLiveEvent, type LiveEvent } from './events';
import { createFixtureSource } from './fixtureSource';

const AT = '2026-11-13T14:05:00Z';
const mustParse = (name: string, payload: unknown): LiveEvent => {
  const event = parseLiveEvent(name, JSON.stringify(payload));
  if (!event) throw new Error(`${name} did not parse`);
  return event;
};

describe('call events: parsing', () => {
  it('parses each event', () => {
    expect(mustParse('call.step', { id: 'a', step: 's', event: 'done', at: AT })).toEqual({ type: 'call.step', id: 'a', step: 's', event: 'done', at: AT });
    expect(mustParse('call.transcript', { id: 'a', at: AT, who: 'caller', text: 'hi' })).toEqual({ type: 'call.transcript', id: 'a', at: AT, who: 'caller', text: 'hi' });
    expect(mustParse('call.ended', { id: 'a', at: AT, reason: 'hangup' })).toEqual({ type: 'call.ended', id: 'a', at: AT, reason: 'hangup' });
    expect(mustParse('flow.published', { flow: 'card-lost', version: 'v004', sha256: 'ab' })).toEqual({ type: 'flow.published', flow: 'card-lost', version: 'v004', sha256: 'ab' });
    expect(mustParse('line.bound', { line: 'main', flow: 'card-lost', version: 'v004' })).toEqual({ type: 'line.bound', line: 'main', flow: 'card-lost', version: 'v004' });
  });

  it('ignores unknown fields in every event payload', () => {
    const extra = { future: 1, nested: { a: [1] } };
    const wire = { id: 'n', line: 'main', flow: 'f', version: 'v1', step: 's', step_type: 'say', agent: null, tier: 'unverified', state: 'live', started_at: AT, step_entered_at: AT, trace_id: null, can: [] };
    const cases: [string, Record<string, unknown>][] = [
      ['call.started', wire],
      ['call.step', { id: 'a', step: 's', event: 'done', at: AT }],
      ['call.transcript', { id: 'a', at: AT, who: 'agent', text: 'hi' }],
      ['call.ended', { id: 'a', at: AT, reason: 'closed' }],
      ['flow.published', { flow: 'f', version: 'v1', sha256: 'ab' }],
      ['line.bound', { line: 'main', flow: 'f', version: 'v1' }],
    ];
    for (const [name, payload] of cases) {
      expect(mustParse(name, { ...payload, ...extra }), name).toEqual(mustParse(name, payload));
    }
    expect(mustParse('reset', extra)).toEqual({ type: 'reset' });
  });

  it('call.ended keeps an unknown reason and takes a null reason or time; an id or a key is still needed; flow.published needs sha256', () => {
    expect(parseLiveEvent('call.ended', JSON.stringify({ id: 'a', at: AT }))).toBeUndefined();
    expect(parseLiveEvent('call.ended', JSON.stringify({ id: null, at: AT, reason: 'x' }))).toBeUndefined();
    expect(mustParse('call.ended', { id: 'a', at: null, reason: null })).toEqual({ type: 'call.ended', id: 'a', at: null, reason: null });
    expect(mustParse('call.started', { id: 'n', line: null, flow: null, version: null, step: null, step_type: null, agent: null, tier: null, state: 'live', started_at: null, step_entered_at: null, trace_id: null, can: [] })).toMatchObject({ call: { line: null, flow: null, version: null } });
    expect(mustParse('call.ended', { id: 'a', at: AT, reason: 'weird' })).toMatchObject({ reason: 'weird' });
    expect(parseLiveEvent('flow.published', JSON.stringify({ flow: 'f', version: 'v1' }))).toBeUndefined();
  });

  it('call.started carries the wire list item', () => {
    const wire = { id: 'n', line: 'main', flow: 'f', version: 'v1', step: 's', step_type: 'say', agent: null, tier: 'unverified', state: 'live', started_at: AT, step_entered_at: AT, trace_id: null, can: [] };
    const event = mustParse('call.started', wire);
    expect(event).toMatchObject({ type: 'call.started', call: { id: 'n', stepType: 'say', traceId: null } });
  });

  it('call.started channel: absent is voice, chat is kept, an unknown string is kept', () => {
    const wire = { id: 'n', line: 'main', flow: 'f', version: 'v1', step: 's', step_type: 'say', agent: null, tier: 'unverified', state: 'live', started_at: AT, step_entered_at: AT, trace_id: null, can: [] };
    expect(mustParse('call.started', wire)).toMatchObject({ call: { channel: 'voice' } });
    expect(mustParse('call.started', { ...wire, channel: 'chat' })).toMatchObject({ call: { channel: 'chat' } });
    expect(mustParse('call.started', { ...wire, channel: 'fax' })).toMatchObject({ call: { channel: 'fax' } });
  });

  it('reads person as person and an unknown transcript speaker as other', () => {
    expect(mustParse('call.transcript', { id: 'a', at: AT, who: 'person', text: 'x' })).toMatchObject({ who: 'person' });
    expect(mustParse('call.transcript', { id: 'a', at: AT, who: 'bot', text: 'x' })).toMatchObject({ who: 'other' });
  });

  it('ignores call.upsert, bad shapes and the old payloads', () => {
    expect(parseLiveEvent('call.upsert', '{}')).toBeUndefined();
    expect(parseLiveEvent('call.step', '{"id":"a"}')).toBeUndefined();
    expect(parseLiveEvent('call.transcript', JSON.stringify({ id: 'a', at: AT, who: 7, text: 'x' }))).toBeUndefined();
    expect(parseLiveEvent('call.ended', '{"callId":"a"}')).toBeUndefined();
    expect(parseLiveEvent('call.started', '{"id":"n"}')).toBeUndefined();
  });
});

describe('call events: nulls from the gateway', () => {
  const client = () => {
    const c = testQueryClient();
    c.setQueryData(apiQuery(endpoints.calls).queryKey, callList(fixtureCalls));
    for (const d of fixtureCallDetails) c.setQueryData(apiQuery(endpoints.call, { params: { id: d.id } }).queryKey, d);
    return c;
  };
  const detail = (c: QueryClient) => c.getQueryData(apiQuery(endpoints.call, { params: { id: 'a210' } }).queryKey);

  it('drops an event without an id', () => {
    expect(parseLiveEvent('call.step', JSON.stringify({ id: null, step: 's', event: 'e', at: AT }))).toBeUndefined();
    expect(parseLiveEvent('call.transcript', JSON.stringify({ id: null, at: AT, who: 'agent', text: 'x' }))).toBeUndefined();
  });

  it('a call.step with a null step or time parses but changes nothing', () => {
    for (const bad of [{ step: null, at: AT }, { step: 's', at: null }]) {
      const c = client();
      const before = detail(c);
      applyLiveEvent(c, mustParse('call.step', { id: 'a210', event: 'done', ...bad }));
      expect(detail(c)).toEqual(before);
    }
  });

  it('a call.step moves a call whose step times are null', () => {
    const c = client();
    c.setQueryData(apiQuery(endpoints.call, { params: { id: 'a210' } }).queryKey, (d) => (d ? { ...d, step: null, stepEnteredAt: null } : d));
    applyLiveEvent(c, mustParse('call.step', { id: 'a210', step: 'next', event: 'done', at: AT }));
    expect(detail(c)).toMatchObject({ step: 'next', stepEnteredAt: AT });
  });

  it('a call.transcript with null at, who and text is kept', () => {
    const c = client();
    const before = detail(c)?.transcript.length ?? 0;
    applyLiveEvent(c, mustParse('call.transcript', { id: 'a210', at: null, who: null, text: null }));
    expect(detail(c)?.transcript).toHaveLength(before + 1);
    expect(detail(c)?.transcript.at(-1)).toEqual({ at: null, who: null, text: null });
  });
});

describe('call events: cache', () => {
  let client: QueryClient;
  const listKey = () => apiQuery(endpoints.calls).queryKey;
  const detailKey = (id: string) => apiQuery(endpoints.call, { params: { id } }).queryKey;
  const list = () => client.getQueryData(listKey());
  const row = (id: string) => list()?.items.find((c) => c.id === id);
  const detail = (id: string) => client.getQueryData(detailKey(id));

  beforeEach(() => {
    client = testQueryClient();
    client.setQueryData(listKey(), callList(fixtureCalls));
    for (const d of fixtureCallDetails) client.setQueryData(detailKey(d.id), d);
  });

  it('call.ended with a null reason and time is applied to the list and the detail', () => {
    applyLiveEvent(client, mustParse('call.ended', { id: 'a210', at: null, reason: null }));
    expect(row('a210')).toMatchObject({ state: 'ended', endedReason: null });
    expect(detail('a210')).toMatchObject({ state: 'ended', endedReason: null });
  });

  it('call.ended keeps the row in the list and copies the reread verification tier into it', async () => {
    const detailBefore = fixtureCallDetails.find((d) => d.id === 'a210');
    if (!detailBefore) throw new Error('no fixture detail');
    client = testQueryClient();
    client.setDefaultOptions({ queries: { gcTime: Infinity, retry: false } });
    client.setQueryData(listKey(), callList(fixtureCalls));
    client.setQueryData(detailKey('a210'), detailBefore);
    setTransport((req) => {
      expect(req.url).toBe('/api/calls/a210');
      return Promise.resolve(new Response(JSON.stringify(wireCallDetail({ ...detailBefore, state: 'ended', tier: 'strong_verified' }))));
    });
    applyLiveEvent(client, mustParse('call.ended', { id: 'a210', at: AT, reason: 'hangup' }));
    expect(row('a210')).toMatchObject({ state: 'ended' });
    await vi.waitFor(() => { expect(row('a210')?.tier).toBe('strong_verified'); });
    expect(row('a210')?.state).toBe('ended');
    expect(list()?.items).toHaveLength(fixtureCalls.length);
    expect(client.getQueryState(listKey())?.isInvalidated).toBe(false);
  });

  it('call.step and call.ended copy the reread agent, step type and tier into the list row (the wall showed the start agent)', async () => {
    const detailBefore = fixtureCallDetails.find((d) => d.id === 'a210');
    if (!detailBefore) throw new Error('no fixture detail');
    client = testQueryClient();
    client.setDefaultOptions({ queries: { gcTime: Infinity, retry: false } });
    client.setQueryData(listKey(), callList(fixtureCalls));
    client.setQueryData(detailKey('a210'), detailBefore);
    for (const [event, agent] of [[mustParse('call.step', { id: 'a210', step: 'next', event: 'done', at: AT }), 'lost_card'], [mustParse('call.ended', { id: 'a210', at: AT, reason: 'hangup' }), 'card_help']] as const) {
      setTransport(() => Promise.resolve(new Response(JSON.stringify(wireCallDetail({ ...detailBefore, agent, stepType: 'agent', tier: 'strong_verified' })))));
      applyLiveEvent(client, event);
      await vi.waitFor(() => { expect(row('a210')).toMatchObject({ agent, stepType: 'agent', tier: 'strong_verified' }); });
    }
  });

  it('call.ended keeps its end time when the reread detail has none (an older row): the length never reverts to the last step', async () => {
    const detailBefore = fixtureCallDetails.find((d) => d.id === 'a210');
    if (!detailBefore) throw new Error('no fixture detail');
    client = testQueryClient();
    client.setDefaultOptions({ queries: { gcTime: Infinity, retry: false } });
    client.setQueryData(listKey(), callList(fixtureCalls));
    client.setQueryData(detailKey('a210'), detailBefore);
    setTransport(() => Promise.resolve(new Response(JSON.stringify(wireCallDetail({ ...detailBefore, state: 'ended', endedAt: null, tier: 'strong_verified' })))));
    applyLiveEvent(client, mustParse('call.ended', { id: 'a210', at: AT, reason: 'hangup' }));
    await vi.waitFor(() => { expect(row('a210')?.tier).toBe('strong_verified'); });
    expect(detail('a210')?.endedAt).toBe(AT);
    expect(row('a210')?.endedAt).toBe(AT);
  });

  it('call.ended gives its time to a row that is already ended without one, and never replaces a known end time', () => {
    client.setQueryData(listKey(), (l) => (l ? { ...l, items: l.items.map((c) => (c.id === 'a210' ? { ...c, state: 'ended' as const, endedReason: 'hangup', endedAt: null } : c)) } : l));
    applyLiveEvent(client, mustParse('call.ended', { id: 'a210', at: AT, reason: 'closed' }));
    expect(row('a210')).toMatchObject({ endedAt: AT, endedReason: 'hangup' });
    applyLiveEvent(client, mustParse('call.ended', { id: 'a210', at: '2026-11-13T15:00:00Z', reason: 'closed' }));
    expect(row('a210')?.endedAt).toBe(AT);
  });

  it('call.started puts a new call on top and ignores a duplicate', () => {
    const [first] = fixtureCalls;
    if (!first) throw new Error('no fixture call');
    const fresh = { ...first, id: 'n1', state: 'live' as const };
    const event: LiveEvent = { type: 'call.started', call: fresh };
    applyLiveEvent(client, event);
    applyLiveEvent(client, event);
    expect(list()?.items[0]?.id).toBe('n1');
    expect(list()?.items.filter((c) => c.id === 'n1')).toHaveLength(1);
    expect(list()?.items).toHaveLength(fixtureCalls.length + 1);
  });

  it('call.step updates step, step_entered_at and appends to the path (list and detail)', () => {
    const before = detail('a210')?.path.length ?? 0;
    applyLiveEvent(client, { type: 'call.step', id: 'a210', step: 'confirm_block', event: 'done', at: AT });
    expect(row('a210')).toMatchObject({ step: 'confirm_block', stepEnteredAt: AT });
    expect(detail('a210')).toMatchObject({ step: 'confirm_block', stepEnteredAt: AT });
    expect(detail('a210')?.path).toHaveLength(before + 1);
    expect(detail('a210')?.path.at(-1)).toEqual({ step: 'confirm_block', event: 'done', at: AT });
  });

  it('call.transcript appends to the detail', () => {
    const before = detail('a210')?.transcript.length ?? 0;
    applyLiveEvent(client, { type: 'call.transcript', id: 'a210', at: AT, who: 'caller', text: 'yes please' });
    expect(detail('a210')?.transcript).toHaveLength(before + 1);
    expect(detail('a210')?.transcript.at(-1)).toEqual({ at: AT, who: 'caller', text: 'yes please' });
  });

  it('call.transcript keeps the line\'s own truncated mark (new lines get no cut event); a null one reads as absent', () => {
    applyLiveEvent(client, mustParse('call.transcript', { id: 'a210', at: AT, who: 'agent', text: 'I can see', seq: 40, final: true, truncated: true, seg: 'g1' }));
    expect(detail('a210')?.transcript.at(-1)).toMatchObject({ text: 'I can see', truncated: true });
    applyLiveEvent(client, mustParse('call.transcript', { id: 'a210', at: AT, who: 'agent', text: 'Next', seq: 41, final: true, truncated: null, seg: null }));
    expect(detail('a210')?.transcript.at(-1)?.truncated).toBeUndefined();
  });

  describe('call.transcript_cut', () => {
    const cut = (seq: number, eventId?: string, who: 'caller' | 'agent' = 'agent'): LiveEvent => ({ type: 'call.transcript_cut', id: 'a210', at: AT, who, seq, ...(eventId ? { eventId } : {}) });
    const line = (seq: number, text: string, who: 'caller' | 'agent' = 'agent', eventId?: string): LiveEvent => ({ type: 'call.transcript', id: 'a210', at: AT, who, text, seq, ...(eventId ? { eventId } : {}) });
    const turns = () => detail('a210')?.transcript ?? [];

    it('parses {id, at, who, seq}, accepts person, ignores unknown fields, drops a missing or bad seq or who', () => {
      expect(mustParse('call.transcript_cut', { id: 'a', at: AT, who: 'agent', seq: 3, future: 1 })).toEqual({ type: 'call.transcript_cut', id: 'a', at: AT, who: 'agent', seq: 3 });
      expect(mustParse('call.transcript_cut', { id: 'a', at: AT, who: 'person', seq: 0 })).toMatchObject({ who: 'person', seq: 0 });
      expect(mustParse('call.transcript_cut', { id: 'a', at: AT, who: 'robot', seq: 0 })).toMatchObject({ who: 'other' });
      for (const seq of [undefined, null, -1, 1.5, '3', true, 1e20, Number.NaN]) {
        expect(parseLiveEvent('call.transcript_cut', JSON.stringify({ id: 'a', at: AT, who: 'agent', seq }))).toBeUndefined();
      }
      expect(parseLiveEvent('call.transcript_cut', JSON.stringify({ id: 'a', at: AT, who: null, seq: 1 }))).toBeUndefined();
      expect(parseLiveEvent('call.transcript_cut', '{')).toBeUndefined();
    });

    it('a cut marks the line of its own speaker when two speakers share a seq', () => {
      applyLiveEvent(client, line(40, 'agent line', 'agent'));
      applyLiveEvent(client, line(40, 'caller line', 'caller'));
      applyLiveEvent(client, cut(40, undefined, 'agent'));
      expect(turns().filter((t) => t.seq === 40).map((t) => [t.who, t.truncated === true])).toEqual([['agent', true], ['caller', false]]);
    });

    it('a cut that came first waits for the line of its own speaker', () => {
      applyLiveEvent(client, cut(41, undefined, 'agent'));
      applyLiveEvent(client, line(41, 'caller line', 'caller'));
      applyLiveEvent(client, line(41, 'agent line', 'agent'));
      expect(turns().filter((t) => t.seq === 41).map((t) => [t.who, t.truncated === true])).toEqual([['caller', false], ['agent', true]]);
    });

    it('call.transcript keeps seq, final and channel when sent, and parses without them', () => {
      expect(mustParse('call.transcript', { id: 'a', at: AT, who: 'agent', text: 'hi', seq: 4, final: true, channel: 'chat+voice' }))
        .toEqual({ type: 'call.transcript', id: 'a', at: AT, who: 'agent', text: 'hi', seq: 4, final: true, channel: 'chat+voice' });
      expect(mustParse('call.transcript', { id: 'a', at: AT, who: 'agent', text: 'hi' })).toEqual({ type: 'call.transcript', id: 'a', at: AT, who: 'agent', text: 'hi' });
      // A bad seq on a line is read as missing: the line is never lost for it. Only the cut's seq is strict.
      for (const seq of [1.5, 1e20, -1, '3']) {
        expect(mustParse('call.transcript', { id: 'a', at: AT, who: 'agent', text: 'hi', seq })).toEqual({ type: 'call.transcript', id: 'a', at: AT, who: 'agent', text: 'hi' });
      }
      expect(parseLiveEvent('call.transcript', JSON.stringify({ id: 'a', at: AT, who: 'agent', text: 'hi', final: 'yes' }))).toBeUndefined();
    });

    it('a transcript line with seq, final and channel all null parses and no cut can match it', () => {
      const parsed = mustParse('call.transcript', { id: 'a210', at: AT, who: 'agent', text: 'n', seq: null, final: null, channel: null });
      expect(parsed).toMatchObject({ type: 'call.transcript', text: 'n' });
      applyLiveEvent(client, parsed);
      applyLiveEvent(client, cut(0));
      expect(turns().at(-1)?.truncated).toBeUndefined();
      expect(turns().some((t) => t.truncated === true)).toBe(false);
    });

    it('the cached line keeps seq, final and channel', () => {
      applyLiveEvent(client, { ...line(7, 'x'), final: true, channel: 'voice' } as LiveEvent);
      expect(turns().at(-1)).toEqual({ at: AT, who: 'agent', text: 'x', seq: 7, final: true, channel: 'voice' });
    });

    it('marks the line with the matching seq, not a later same-speaker line', () => {
      applyLiveEvent(client, line(10, 'first'));
      applyLiveEvent(client, line(11, 'wait', 'caller'));
      applyLiveEvent(client, line(12, 'second'));
      applyLiveEvent(client, cut(10));
      expect(turns().filter((t) => t.truncated === true)).toHaveLength(1);
      expect(turns().find((t) => t.seq === 10)?.truncated).toBe(true);
      expect(turns().find((t) => t.seq === 12)?.truncated).toBeUndefined();
    });

    it('a cut while the call detail is not cached is ignored without throwing (lost by design)', () => {
      client.removeQueries({ queryKey: detailKey('a210') });
      expect(() => {
        applyLiveEvent(client, cut(5));
      }).not.toThrow();
      applyLiveEvent(client, line(5, 'x'));
      expect(turns()).toEqual([]);
    });

    it('a pending cut marks a live line that dedupes onto the fetched copy, and takes its seq', () => {
      const fetched = { at: AT, who: 'agent' as const, text: 'fetched line' };
      client.setQueryData(detailKey('a210'), (d) => (d ? { ...d, transcript: [...d.transcript, fetched] } : d));
      applyLiveEvent(client, cut(9));
      applyLiveEvent(client, line(9, 'fetched line', 'agent', '30'));
      expect(turns().filter((t) => t.text === 'fetched line')).toEqual([{ ...fetched, seq: 9, truncated: true }]);
      applyLiveEvent(client, line(9, 'again', 'agent'));
      expect(turns().find((t) => t.text === 'again')?.truncated).toBeUndefined();
    });

    it('a live line that dedupes onto the fetched copy gives it its seq so a later cut matches', () => {
      const fetched = { at: AT, who: 'agent' as const, text: 'fetched two' };
      client.setQueryData(detailKey('a210'), (d) => (d ? { ...d, transcript: [...d.transcript, fetched] } : d));
      applyLiveEvent(client, line(14, 'fetched two', 'agent', '31'));
      applyLiveEvent(client, cut(14));
      expect(turns().find((t) => t.text === 'fetched two')).toMatchObject({ seq: 14, truncated: true });
    });

    it('a fetched copy with a different seq is not deduped onto: the live line is appended', () => {
      const fetched = { at: AT, who: 'agent' as const, text: 'same words', seq: 4 };
      client.setQueryData(detailKey('a210'), (d) => (d ? { ...d, transcript: [...d.transcript, fetched] } : d));
      applyLiveEvent(client, line(5, 'same words', 'agent', '40'));
      expect(turns().filter((t) => t.text === 'same words').map((t) => t.seq)).toEqual([4, 5]);
    });

    it('a live line dedupes onto an already truncated fetched copy and it stays marked once', () => {
      const fetched = { at: AT, who: 'agent' as const, text: 'cut copy', seq: 6, truncated: true };
      client.setQueryData(detailKey('a210'), (d) => (d ? { ...d, transcript: [...d.transcript, fetched] } : d));
      applyLiveEvent(client, line(6, 'cut copy', 'agent', '41'));
      expect(turns().filter((t) => t.text === 'cut copy')).toEqual([fetched]);
    });

    it('an interim that dedupes onto a fetched copy neither marks it nor consumes the pending cut', () => {
      const fetched = { at: AT, who: 'agent' as const, text: 'interim words' };
      client.setQueryData(detailKey('a210'), (d) => (d ? { ...d, transcript: [...d.transcript, fetched] } : d));
      applyLiveEvent(client, cut(8));
      applyLiveEvent(client, { ...line(8, 'interim words', 'agent', '42'), final: false } as LiveEvent);
      expect(turns().find((t) => t.text === 'interim words')?.truncated).toBeUndefined();
      applyLiveEvent(client, { ...line(8, 'interim words final'), final: true } as LiveEvent);
      expect(turns().find((t) => t.text === 'interim words final')?.truncated).toBe(true);
    });

    it('known gap: after a refetch a REST copy with truncated keeps the mark, one without loses it', () => {
      applyLiveEvent(client, line(70, 'marked live'));
      applyLiveEvent(client, cut(70));
      expect(turns().find((t) => t.seq === 70)?.truncated).toBe(true);
      const refetch = (copy: { text: string; truncated?: boolean }) =>
        client.setQueryData(detailKey('a210'), (d) => (d ? { ...d, transcript: [{ at: AT, who: 'agent' as const, ...copy }] } : d));
      refetch({ text: 'marked live', truncated: true });
      expect(turns()[0]?.truncated).toBe(true);
      refetch({ text: 'marked live' });
      expect(turns()[0]?.truncated).toBeUndefined();
      applyLiveEvent(client, cut(70));
      expect(turns()[0]?.truncated).toBeUndefined();
    });

    it('a fetched line carrying seq 9 is marked by a cut seq 9; a fetched truncated line stays marked', () => {
      const fetched = [{ at: AT, who: 'agent' as const, text: 'rest nine', seq: 9 }, { at: AT, who: 'agent' as const, text: 'rest cut', seq: 3, truncated: true }];
      client.setQueryData(detailKey('a210'), (d) => (d ? { ...d, transcript: [...d.transcript, ...fetched] } : d));
      expect(turns().find((t) => t.text === 'rest cut')?.truncated).toBe(true);
      applyLiveEvent(client, cut(9));
      expect(turns().find((t) => t.text === 'rest nine')).toMatchObject({ seq: 9, truncated: true });
      expect(turns().find((t) => t.seq === 3)?.truncated).toBe(true);
    });

    it('with an interim and a final line sharing a seq, the cut marks only the final', () => {
      applyLiveEvent(client, { ...line(5, 'hel'), final: false } as LiveEvent);
      applyLiveEvent(client, { ...line(5, 'hello'), final: true } as LiveEvent);
      applyLiveEvent(client, cut(5));
      expect(turns().find((t) => t.text === 'hel')?.truncated).toBeUndefined();
      expect(turns().find((t) => t.text === 'hello')?.truncated).toBe(true);
    });

    it('a cut that comes first is not consumed by the interim; only the final is marked', () => {
      applyLiveEvent(client, cut(5));
      applyLiveEvent(client, { ...line(5, 'hel'), final: false } as LiveEvent);
      applyLiveEvent(client, { ...line(5, 'hello'), final: true } as LiveEvent);
      expect(turns().find((t) => t.text === 'hel')?.truncated).toBeUndefined();
      expect(turns().find((t) => t.text === 'hello')?.truncated).toBe(true);
    });

    it('call.ended drops the call\'s pending cuts', () => {
      applyLiveEvent(client, cut(60));
      applyLiveEvent(client, { type: 'call.ended', id: 'a210', at: AT, reason: 'hangup' });
      applyLiveEvent(client, line(60, 'after'));
      expect(turns().find((t) => t.seq === 60)?.truncated).toBeUndefined();
    });

    it('reset drops pending cuts', () => {
      applyLiveEvent(client, cut(61));
      applyLiveEvent(client, { type: 'reset' });
      applyLiveEvent(client, line(61, 'after'));
      expect(turns().find((t) => t.seq === 61)?.truncated).toBeUndefined();
    });

    it('a cut for a later seq never marks an earlier same-speaker line', () => {
      applyLiveEvent(client, line(10, 'first'));
      applyLiveEvent(client, cut(12));
      expect(turns().some((t) => t.truncated === true)).toBe(false);
    });

    it('a cut that arrives before its line marks the line when it arrives', () => {
      applyLiveEvent(client, cut(20));
      applyLiveEvent(client, line(20, 'late'));
      expect(turns().at(-1)).toMatchObject({ seq: 20, text: 'late', truncated: true });
      applyLiveEvent(client, line(21, 'next'));
      expect(turns().at(-1)?.truncated).toBeUndefined();
    });

    it('a cut for a seq that never arrives marks nothing', () => {
      applyLiveEvent(client, cut(30));
      applyLiveEvent(client, line(31, 'other'));
      expect(turns().some((t) => t.truncated === true)).toBe(false);
    });

    it('keeps at most 50 pending cuts per call, dropping the oldest', () => {
      for (let seq = 100; seq < 151; seq += 1) applyLiveEvent(client, cut(seq));
      applyLiveEvent(client, line(100, 'old'));
      applyLiveEvent(client, line(150, 'new'));
      expect(turns().find((t) => t.seq === 100)?.truncated).toBeUndefined();
      expect(turns().find((t) => t.seq === 150)?.truncated).toBe(true);
    });

    it('a replayed cut (same event id) and a second cut are no-ops', () => {
      applyLiveEvent(client, line(40, 'one'));
      applyLiveEvent(client, cut(40, '7'));
      const once = JSON.stringify(turns());
      applyLiveEvent(client, cut(40, '7'));
      applyLiveEvent(client, cut(40, '8'));
      expect(JSON.stringify(turns())).toBe(once);
    });

    it('does nothing for an unknown call', () => {
      const snapshot = JSON.stringify(turns());
      applyLiveEvent(client, { type: 'call.transcript_cut', id: 'zzz', at: AT, who: 'agent', seq: 1 });
      expect(JSON.stringify(turns())).toBe(snapshot);
    });
  });

  describe('call.transcript dedupe', () => {
    const turns = () => detail('a210')?.transcript ?? [];
    const say = (eventId?: string, text = 'yes', at = AT): LiveEvent => ({ type: 'call.transcript', id: 'a210', at, who: 'caller', text, ...(eventId ? { eventId } : {}) });

    it('a live event with a new id that matches a fetched turn is shown once', () => {
      const t = turns()[0];
      if (!t) throw new Error('fixture has no turn');
      const before = turns().length;
      applyLiveEvent(client, { type: 'call.transcript', id: 'a210', at: t.at, who: t.who, text: t.text, eventId: '1' });
      expect(turns()).toHaveLength(before);
    });

    it('then a second identical live event with another id is kept (a repeated yes)', () => {
      const t = turns()[0];
      if (!t) throw new Error('fixture has no turn');
      const before = turns().length;
      const dup = { type: 'call.transcript', id: 'a210', at: t.at, who: t.who, text: t.text } as const;
      applyLiveEvent(client, { ...dup, eventId: '1' });
      applyLiveEvent(client, { ...dup, eventId: '2' });
      expect(turns()).toHaveLength(before + 1);
    });

    it('the same id twice is applied once', () => {
      const before = turns().length;
      applyLiveEvent(client, say('7'));
      applyLiveEvent(client, say('7'));
      expect(turns()).toHaveLength(before + 1);
    });

    it('without an id identical lines dedupe', () => {
      const before = turns().length;
      applyLiveEvent(client, say());
      applyLiveEvent(client, say());
      expect(turns()).toHaveLength(before + 1);
    });

    it('keeps arrival order', () => {
      const before = turns().length;
      applyLiveEvent(client, say('1', 'a'));
      applyLiveEvent(client, say('2', 'b'));
      applyLiveEvent(client, say('3', 'a'));
      expect(turns().slice(before).map((t) => t.text)).toEqual(['a', 'b', 'a']);
    });
  });

  it('call.ended sets state ended in the list and the detail', () => {
    expect(detail('a210')?.endedReason).toBeNull();
    applyLiveEvent(client, { type: 'call.ended', id: 'a210', at: AT, reason: 'expired' });
    expect(row('a210')).toMatchObject({ state: 'ended', endedReason: 'expired' });
    expect(detail('a210')).toMatchObject({ state: 'ended', endedReason: 'expired' });
  });

  it('is idempotent: the same event twice changes nothing more', () => {
    const events: LiveEvent[] = [
      { type: 'call.step', id: 'a210', step: 'confirm_block', event: 'done', at: AT },
      { type: 'call.transcript', id: 'a210', at: AT, who: 'caller', text: 'yes please' },
      { type: 'call.ended', id: 'a210', at: AT, reason: 'hangup' },
    ];
    events.forEach((e) => { applyLiveEvent(client, e); });
    const once = JSON.stringify([list(), detail('a210')]);
    events.forEach((e) => { applyLiveEvent(client, e); });
    expect(JSON.stringify([list(), detail('a210')])).toBe(once);
  });

  it('keeps the newest step when events arrive out of order, but still records the path', () => {
    applyLiveEvent(client, { type: 'call.step', id: 'a210', step: 'block', event: 'yes', at: '2026-11-13T14:06:00Z' });
    applyLiveEvent(client, { type: 'call.step', id: 'a210', step: 'confirm_block', event: 'done', at: AT });
    expect(row('a210')?.step).toBe('block');
    expect(detail('a210')?.step).toBe('block');
    expect(detail('a210')?.path.map((p) => p.step)).toContain('confirm_block');
  });

  it('ignores events for a call it does not hold, and never throws', () => {
    const snapshot = JSON.stringify(list());
    applyLiveEvent(client, { type: 'call.step', id: 'zzz', step: 's', event: 'e', at: AT });
    applyLiveEvent(client, { type: 'call.transcript', id: 'zzz', at: AT, who: 'agent', text: 'x' });
    applyLiveEvent(client, { type: 'call.ended', id: 'zzz', at: AT, reason: 'hangup' });
    expect(JSON.stringify(list())).toBe(snapshot);
    expect(detail('zzz')).toBeUndefined();
    const empty = testQueryClient();
    expect(() => { applyLiveEvent(empty, { type: 'call.ended', id: 'a', at: AT, reason: 'hangup' }); }).not.toThrow();
  });

  it('flow.published and line.bound refetch the flows and lines queries', () => {
    const spy = vi.spyOn(client, 'invalidateQueries');
    applyLiveEvent(client, { type: 'flow.published', flow: 'card-lost', version: 'v004', sha256: 'ab' });
    expect(spy).toHaveBeenLastCalledWith({ queryKey: [endpoints.flows.key] });
    applyLiveEvent(client, { type: 'line.bound', line: 'main', flow: 'card-lost', version: 'v004' });
    expect(spy).toHaveBeenLastCalledWith({ queryKey: [endpoints.lines.key] });
    expect(spy).toHaveBeenCalledWith({ queryKey: [endpoints.shadowedLines.key] });
  });
});

describe('reset', () => {
  it('refetches the calls list and every open call detail, then carries on', () => {
    const client = testQueryClient();
    const listKey = apiQuery(endpoints.calls).queryKey;
    const detailKey = apiQuery(endpoints.call, { params: { id: 'a210' } }).queryKey;
    client.setQueryData(listKey, callList(fixtureCalls));
    client.setQueryData(detailKey, fixtureCallDetails[0]);
    applyLiveEvent(client, { type: 'reset' });
    expect(client.getQueryState(listKey)?.isInvalidated).toBe(true);
    expect(client.getQueryState(detailKey)?.isInvalidated).toBe(true);
    applyLiveEvent(client, { type: 'call.step', id: 'a210', step: 'block', event: 'yes', at: '2026-11-13T14:06:00Z' });
    expect(client.getQueryData(detailKey)?.step).toBe('block');
  });
});

describe('fixture event source', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('emits call.started, call.step, call.transcript and call.ended that all parse', () => {
    vi.useFakeTimers();
    const source = createFixtureSource('/api/events');
    const seen: string[] = [];
    const emitted: string[] = [];
    for (const name of ['call.started', 'call.step', 'call.transcript', 'call.ended', 'queue.counts']) {
      source.addEventListener(name, (event) => {
        expect(parseLiveEvent(name, event.data), `${name} payload`).toBeDefined();
        seen.push(name);
        emitted.push(event.data);
      });
    }
    vi.advanceTimersByTime(50 + 6000 * 10);
    source.close();
    expect(emitted.join('\n')).toContain('"reason":"hangup"');
    expect(new Set(seen)).toEqual(new Set(['call.started', 'call.step', 'call.transcript', 'call.ended', 'queue.counts']));
  });
});
