import type { QueryClient } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiQuery, endpoints } from '@/api';
import { callList, fixtureCallDetails, fixtureCalls } from '@/api/fixtures/data';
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
    expect(mustParse('call.ended', { id: 'a', at: AT })).toEqual({ type: 'call.ended', id: 'a', at: AT });
    expect(mustParse('flow.published', { flow: 'card-lost', version: 'v004' })).toEqual({ type: 'flow.published', flow: 'card-lost', version: 'v004' });
    expect(mustParse('line.bound', { line: 'main', flow: 'card-lost', version: 'v004' })).toEqual({ type: 'line.bound', line: 'main', flow: 'card-lost', version: 'v004' });
  });

  it('call.started carries the wire list item', () => {
    const wire = { id: 'n', line: 'main', flow: 'f', version: 'v1', step: 's', step_type: 'say', agent: null, tier: 'unverified', state: 'live', started_at: AT, step_entered_at: AT, trace_id: null, can: [] };
    const event = mustParse('call.started', wire);
    expect(event).toMatchObject({ type: 'call.started', call: { id: 'n', stepType: 'say', traceId: null } });
  });

  it('ignores call.upsert, bad shapes and the old payloads', () => {
    expect(parseLiveEvent('call.upsert', '{}')).toBeUndefined();
    expect(parseLiveEvent('call.step', '{"id":"a"}')).toBeUndefined();
    expect(parseLiveEvent('call.transcript', JSON.stringify({ id: 'a', at: AT, who: 'bot', text: 'x' }))).toBeUndefined();
    expect(parseLiveEvent('call.ended', '{"callId":"a"}')).toBeUndefined();
    expect(parseLiveEvent('call.started', '{"id":"n"}')).toBeUndefined();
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

  it('call.ended sets state ended in the list and the detail', () => {
    applyLiveEvent(client, { type: 'call.ended', id: 'a210', at: AT });
    expect(row('a210')?.state).toBe('ended');
    expect(detail('a210')?.state).toBe('ended');
  });

  it('is idempotent: the same event twice changes nothing more', () => {
    const events: LiveEvent[] = [
      { type: 'call.step', id: 'a210', step: 'confirm_block', event: 'done', at: AT },
      { type: 'call.transcript', id: 'a210', at: AT, who: 'caller', text: 'yes please' },
      { type: 'call.ended', id: 'a210', at: AT },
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
    applyLiveEvent(client, { type: 'call.ended', id: 'zzz', at: AT });
    expect(JSON.stringify(list())).toBe(snapshot);
    expect(detail('zzz')).toBeUndefined();
    const empty = testQueryClient();
    expect(() => { applyLiveEvent(empty, { type: 'call.ended', id: 'a', at: AT }); }).not.toThrow();
  });

  it('flow.published and line.bound refetch the flows and lines queries', () => {
    const spy = vi.spyOn(client, 'invalidateQueries');
    applyLiveEvent(client, { type: 'flow.published', flow: 'card-lost', version: 'v004' });
    expect(spy).toHaveBeenLastCalledWith({ queryKey: [endpoints.flows.key] });
    applyLiveEvent(client, { type: 'line.bound', line: 'main', flow: 'card-lost', version: 'v004' });
    expect(spy).toHaveBeenLastCalledWith({ queryKey: [endpoints.lines.key] });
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
    for (const name of ['call.started', 'call.step', 'call.transcript', 'call.ended', 'queue.counts']) {
      source.addEventListener(name, (event) => {
        expect(parseLiveEvent(name, event.data), `${name} payload`).toBeDefined();
        seen.push(name);
      });
    }
    vi.advanceTimersByTime(50 + 6000 * 10);
    source.close();
    expect(new Set(seen)).toEqual(new Set(['call.started', 'call.step', 'call.transcript', 'call.ended', 'queue.counts']));
  });
});
