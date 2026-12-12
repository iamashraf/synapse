import { beforeEach, describe, expect, it } from 'vitest';
import { request, setTransport } from './client';
import { endpoints } from './endpoints';
import { setFixtureUser } from './fixtures/control';
import { fixtureCallDetails, fixtureCalls, fixtureGraph } from './fixtures/data';
import { parseCall, parseCallDetail, parseCallList, parseHealth } from './schemas';
import { ShapeError } from './validate';

const item = {
  id: 'k1', line: 'main', flow: 'card-lost', version: 'v002', step: 'greet', step_type: 'say', agent: null,
  tier: 'unverified', state: 'live', started_at: '2026-11-13T14:00:00Z', step_entered_at: '2026-11-13T14:00:01Z',
  trace_id: '0'.repeat(32), can: ['calls.read'],
};
const detail = {
  ...item,
  trace_ref: null,
  transcript: [{ at: '2026-11-13T14:00:02Z', who: 'caller', text: 'hi' }],
  path: [{ step: 'greet', event: 'start', at: '2026-11-13T14:00:01Z' }],
  graph_ref: { flow: 'card-lost', version: 'v002' },
};

describe('call parsers: channel', () => {
  it('defaults to voice when absent or null and keeps chat and unknown values', () => {
    const { channel: _drop, ...bare } = { ...item, channel: 'x' };
    expect(parseCall(bare).channel).toBe('voice');
    expect(parseCall({ ...bare, channel: null }).channel).toBe('voice');
    expect(parseCall({ ...bare, channel: 'chat' }).channel).toBe('chat');
    expect(parseCallDetail({ ...detail, channel: 'chat' }).channel).toBe('chat');
    expect(() => parseCall({ ...bare, channel: 5 })).toThrow(ShapeError);
  });
});

describe('call parser: speakers', () => {
  it('accepts who person and reads an unknown speaker as other', () => {
    const withWho = (who: string) => ({ ...detail, transcript: [{ at: null, who, text: 'hi' }] });
    expect(parseCallDetail(withWho('person')).transcript[0]?.who).toBe('person');
    expect(parseCallDetail(withWho('staff')).transcript[0]?.who).toBe('other');
    expect(() => parseCallDetail({ ...detail, transcript: [{ at: null, who: 7, text: 'hi' }] })).toThrow(ShapeError);
  });
});

describe('call parser: transcript seq and truncated', () => {
  const withLine = (extra: object) => ({ ...detail, transcript: [{ at: null, who: 'agent', text: 'hi', ...extra }] });
  it('reads null as missing, keeps a real seq and truncated, reads a bad seq as missing', () => {
    expect(parseCallDetail(withLine({ seq: null, truncated: null })).transcript[0]).toEqual({ at: null, who: 'agent', text: 'hi' });
    expect(parseCallDetail(withLine({ seq: 9, truncated: true })).transcript[0]).toMatchObject({ seq: 9, truncated: true });
    // The server lets any int >= 0 through: a bad seq keeps the line, without a seq, and never fails the call.
    for (const seq of [1e20, 1.5, -1, '3', true]) expect(parseCallDetail(withLine({ seq })).transcript[0]).toEqual({ at: null, who: 'agent', text: 'hi' });
    expect(() => parseCallDetail(withLine({ truncated: 'yes' }))).toThrow(ShapeError);
  });
});

describe('call parsers: nulls from the gateway', () => {
  it('accepts a null line, flow and version on an item and a detail; a number is still a failure', () => {
    const nulls = { line: null, flow: null, version: null };
    expect(parseCall({ ...item, ...nulls })).toMatchObject(nulls);
    expect(parseCallDetail({ ...detail, ...nulls })).toMatchObject(nulls);
    expect(parseCallList({ items: [{ ...item, ...nulls }], next: null }).items).toHaveLength(1);
    expect(() => parseCall({ ...item, line: 5 })).toThrow(ShapeError);
  });

  it('reads the memory counts, and a bad count is a failure', () => {
    expect(parseCallDetail(detail).memory).toBeUndefined();
    expect(parseCallDetail({ ...detail, memory: null }).memory ?? null).toBeNull();
    expect(parseCallDetail({ ...detail, memory: { facts: 3, open_items: 1 } }).memory).toEqual({ facts: 3, openItems: 1 });
    expect(() => parseCallDetail({ ...detail, memory: { facts: '3', open_items: 1 } })).toThrow(ShapeError);
  });

  it('accepts a null graph_ref and null members; a number member is still a failure', () => {
    expect(parseCallDetail({ ...detail, graph_ref: null }).graphRef).toBeNull();
    expect(parseCallDetail({ ...detail, graph_ref: { flow: null, version: null } }).graphRef).toEqual({ flow: null, version: null });
    expect(() => parseCallDetail({ ...detail, graph_ref: { flow: 5, version: null } })).toThrow(ShapeError);
  });

  it('accepts null step, step_type, agent, times and tier on an item', () => {
    const parsed = parseCall({ ...item, step: null, step_type: null, agent: null, started_at: null, step_entered_at: null, tier: null });
    expect(parsed).toMatchObject({ step: null, stepType: null, agent: null, startedAt: null, stepEnteredAt: null, tier: null });
  });

  it('keeps the good items when one has a null id or a wrong type', () => {
    const list = parseCallList({ items: [{ ...item, id: 'g1' }, { ...item, id: null }, { ...item, id: 'g2' }], next: null });
    expect(list.items.map((c) => c.id)).toEqual(['g1', 'g2']);
    expect(list.dropped).toBe(1);
    expect(parseCallList({ items: [{ ...item, id: 5 }, { ...item, id: 'g3' }], next: null })).toMatchObject({ dropped: 1, items: [{ id: 'g3' }] });
    expect(() => parseCall({ ...item, id: null })).toThrow(ShapeError);
    expect(() => parseCallDetail({ ...detail, id: null })).toThrow(ShapeError);
  });

  it('keeps a call whose wall row carries an attention reason or watcher this console does not know', () => {
    const overview = { agents: [], person: false, mood: [], worst: {}, note: { watcher: 'newwatcher', value: 'x', reason: 'r' }, interventions: {}, score: null, summary: null, attention: ['newreason'] };
    const list = parseCallList({ items: [{ ...item, overview }], next: null });
    expect(list.dropped).toBe(0);
    expect(list.items[0]?.overview?.attention).toEqual(['other']);
  });

  it('accepts nulls in the detail path and transcript', () => {
    const parsed = parseCallDetail({
      ...detail,
      path: [{ step: null, event: null, at: null }],
      transcript: [{ at: null, who: null, text: null }],
    });
    expect(parsed.path).toEqual([{ step: null, event: null, at: null }]);
    expect(parsed.transcript[0]).toMatchObject({ at: null, who: null, text: null });
    expect(() => parseCallDetail({ ...detail, transcript: [{ at: 'x', who: 7, text: 'x' }] })).toThrow(ShapeError);
    expect(parseCallDetail({ ...detail, transcript: [{ at: 'x', who: 'bot', text: 'x' }] }).transcript[0]?.who).toBe('other');
  });
});

describe('call parsers', () => {
  it('maps snake_case wire names and keeps null trace_id and agent', () => {
    const parsed = parseCall({ ...item, trace_id: null });
    expect(parsed.stepType).toBe('say');
    expect(parsed.stepEnteredAt).toBe('2026-11-13T14:00:01Z');
    expect(parsed.traceId).toBeNull();
    expect(parsed.agent).toBeNull();
    expect(parseCall({ ...item, tier: 'some-other-tier' }).tier).toBe('some-other-tier');
  });

  it('rejects malformed items', () => {
    const bad = (patch: Record<string, unknown>) => () => parseCall({ ...item, ...patch });
    expect(bad({ state: 'paused' })).toThrow(ShapeError);
    expect(bad({ trace_id: 'abc' })).toThrow(ShapeError);
    expect(bad({ trace_id: 'G'.repeat(32) })).toThrow(ShapeError);
    expect(bad({ trace_id: undefined })).toThrow(ShapeError);
    expect(bad({ step: 3 })).toThrow(ShapeError);
    expect(bad({ can: 'x' })).toThrow(ShapeError);
  });

  it('parses the list with its cursor', () => {
    expect(parseCallList({ items: [item], next: null }).items).toHaveLength(1);
    expect(parseCallList({ items: [{ ...item, id: 1 }], next: null })).toMatchObject({ items: [], dropped: 1 });
  });

  it('parses the detail and rejects a bad transcript, path or graph_ref', () => {
    const parsed = parseCallDetail(detail);
    expect(parsed.traceRef).toBeNull();
    expect(parsed.graphRef).toEqual({ flow: 'card-lost', version: 'v002' });
    expect(parsed.transcript[0]?.who).toBe('caller');
    expect(parsed.path[0]?.event).toBe('start');
    const bad = (patch: Record<string, unknown>) => () => parseCallDetail({ ...detail, ...patch });
    expect(bad({ transcript: [{ at: 't', who: 7, text: 'x' }] })).toThrow(ShapeError);
    expect(bad({ transcript: [{ at: 't', text: 'x' }] })).toThrow(ShapeError);
    expect(bad({ path: [{ step: 'a' }] })).toThrow(ShapeError);
    expect(bad({ graph_ref: { flow: 'f' } })).toThrow(ShapeError);
    expect(bad({ trace_ref: 5 })).toThrow(ShapeError);
  });
});

describe('contract v1.3 call fields', () => {
  it('ignores unknown fields on the item, the list and the detail', () => {
    const extra = { future: 1, nested: { a: 1 } };
    expect(parseCall({ ...item, ...extra })).toEqual(parseCall(item));
    expect(parseCallList({ items: [{ ...item, ...extra }], next: null, ...extra }).items[0]).toEqual(parseCall(item));
    expect(parseCallDetail({ ...detail, ...extra, transcript: [{ ...detail.transcript[0], ...extra }], path: [{ ...detail.path[0], ...extra }] })).toEqual(parseCallDetail(detail));
  });

  it('reads ended_reason: null while live, a string once ended, null when absent', () => {
    expect(parseCallDetail({ ...detail, ended_reason: null }).endedReason).toBeNull();
    expect(parseCallDetail(detail).endedReason).toBeNull();
    expect(parseCallDetail({ ...detail, state: 'ended', ended_reason: 'expired' }).endedReason).toBe('expired');
    expect(parseCall({ ...item, state: 'ended', ended_reason: 'hangup' }).endedReason).toBe('hangup');
    expect(() => parseCall({ ...item, ended_reason: 4 })).toThrow(ShapeError);
  });

  it('accepts a transcript flag that is absent, null or an injection mark', () => {
    const turn = detail.transcript[0];
    const parse = (flag: unknown) => parseCallDetail({ ...detail, transcript: [{ ...turn, flag }] }).transcript[0]?.flag;
    expect(parse(undefined)).toBeUndefined();
    expect(parse(null)).toBeUndefined();
    expect(parse({ kind: 'injection', reason: 'looks like a command' })).toEqual({ kind: 'injection', reason: 'looks like a command' });
    expect(() => parse({ kind: 'other', reason: 'x' })).toThrow(ShapeError);
  });

  it('has one ended fixture per reason, and null on live calls', () => {
    const ended = fixtureCalls.filter((c) => c.state === 'ended').map((c) => c.endedReason);
    expect(new Set(ended)).toEqual(new Set(['hangup', 'closed', 'expired']));
    expect(fixtureCalls.filter((c) => c.state === 'live').every((c) => c.endedReason === null)).toBe(true);
  });
});

describe('health', () => {
  it('parses ok and dev_banner, ignoring unknown fields, and the fixture says dev_banner true', async () => {
    expect(parseHealth({ ok: true, dev_banner: false, version: 'x' })).toEqual({ ok: true, devBanner: false });
    expect(() => parseHealth({ ok: true })).toThrow(ShapeError);
    expect(await request(endpoints.health)).toEqual({ ok: true, devBanner: true });
  });
});

describe('call endpoints', () => {
  beforeEach(() => {
    setFixtureUser('supervisor');
  });

  it('asks only for live calls', async () => {
    const urls: string[] = [];
    setTransport((req) => {
      urls.push(req.url);
      return Promise.resolve(new Response(JSON.stringify({ items: [], next: null })));
    });
    await request(endpoints.calls);
    expect(urls).toEqual(['/api/calls?state=all']);
    setTransport(undefined);
  });

  it('serves the list and each detail from fixtures, and 404s an unknown call', async () => {
    const list = await request(endpoints.calls);
    expect(list.items.map((c) => c.id)).toEqual(fixtureCalls.map((c) => c.id));
    const found = await request(endpoints.call, { params: { id: 'a210' } });
    expect(found.graphRef?.flow).toBe(found.flow);
    await expect(request(endpoints.call, { params: { id: 'nope' } })).rejects.toMatchObject({ status: 404 });
  });
});

describe('wall fixtures', () => {
  const live = fixtureCalls.filter((c) => c.state === 'live');
  const lineBinding = (id: string) => fixtureCalls.filter((c) => c.line === id).map((c) => `${c.flow}@${c.version}`);

  it('has about 11 live and 3 ended calls over the lines', () => {
    expect(live).toHaveLength(11);
    expect(fixtureCalls.filter((c) => c.state === 'ended')).toHaveLength(3);
    expect(new Set(lineBinding('main'))).toEqual(new Set(['card-lost@v002']));
    expect(new Set(lineBinding('test-line'))).toEqual(new Set(['card-lost@v003']));
    expect(new Set(fixtureCalls.filter((c) => !['main', 'test-line', 'long-line', 'de-line'].includes(c.line ?? '')).map((c) => `${c.flow}@${c.version}`))).toEqual(new Set(['branch-hours@v001']));
    expect(new Set(fixtureCalls.map((c) => c.id)).size).toBe(fixtureCalls.length);
  });

  it('puts every call on a real step of its flow version, with that step type', () => {
    for (const call of fixtureCalls) {
      const node = fixtureGraph(call.flow ?? '', call.version ?? '').nodes.find((n) => n.id === call.step);
      expect(node, `${call.id} step ${call.step}`).toBeDefined();
      expect(node?.type).toBe(call.stepType);
    }
    expect(fixtureCalls.some((c) => c.flow === 'card-lost' && c.version === 'v002')).toBe(true);
  });

  it('covers the awkward cases: trace set and null, injected text, long transcript, empty path', () => {
    const d = fixtureCallDetails;
    expect(d.some((c) => c.traceId !== null && c.traceRef !== null)).toBe(true);
    expect(d.some((c) => c.traceId === null && c.traceRef === null)).toBe(true);
    expect(d.some((c) => c.transcript.some((t) => t.who === 'caller' && /ignore (all|your) (previous|prior) instructions/i.test(t.text ?? '')))).toBe(true);
    expect(d.some((c) => c.transcript.length >= 50)).toBe(true);
    expect(d.some((c) => c.path.length === 0)).toBe(true);
  });

  it('keeps each detail consistent with its list item', () => {
    for (const call of fixtureCalls) {
      const found = fixtureCallDetails.find((c) => c.id === call.id);
      expect(found).toMatchObject(call);
      expect(found?.graphRef).toEqual({ flow: call.flow, version: call.version, source: 'flows' });
    }
  });
});
