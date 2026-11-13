import { beforeEach, describe, expect, it } from 'vitest';
import { request, setTransport } from './client';
import { endpoints } from './endpoints';
import { setFixtureUser } from './fixtures/control';
import { fixtureCallDetails, fixtureCalls, fixtureGraph } from './fixtures/data';
import { parseCall, parseCallDetail, parseCallList } from './schemas';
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
    expect(() => parseCallList({ items: [{ ...item, id: 1 }], next: null })).toThrow(ShapeError);
  });

  it('parses the detail and rejects a bad transcript, path or graph_ref', () => {
    const parsed = parseCallDetail(detail);
    expect(parsed.traceRef).toBeNull();
    expect(parsed.graphRef).toEqual({ flow: 'card-lost', version: 'v002' });
    expect(parsed.transcript[0]?.who).toBe('caller');
    expect(parsed.path[0]?.event).toBe('start');
    const bad = (patch: Record<string, unknown>) => () => parseCallDetail({ ...detail, ...patch });
    expect(bad({ transcript: [{ at: 't', who: 'bot', text: 'x' }] })).toThrow(ShapeError);
    expect(bad({ path: [{ step: 'a' }] })).toThrow(ShapeError);
    expect(bad({ graph_ref: { flow: 'f' } })).toThrow(ShapeError);
    expect(bad({ trace_ref: 5 })).toThrow(ShapeError);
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
    expect(urls).toEqual(['/api/calls?state=live']);
    setTransport(undefined);
  });

  it('serves the list and each detail from fixtures, and 404s an unknown call', async () => {
    const list = await request(endpoints.calls);
    expect(list.items.map((c) => c.id)).toEqual(fixtureCalls.map((c) => c.id));
    const found = await request(endpoints.call, { params: { id: 'a210' } });
    expect(found.graphRef.flow).toBe(found.flow);
    await expect(request(endpoints.call, { params: { id: 'nope' } })).rejects.toMatchObject({ status: 404 });
  });
});

describe('wall fixtures', () => {
  const live = fixtureCalls.filter((c) => c.state === 'live');
  const lineBinding = (id: string) => fixtureCalls.filter((c) => c.line === id).map((c) => `${c.flow}@${c.version}`);

  it('has about 8 live and 2 ended calls over the three lines', () => {
    expect(live).toHaveLength(8);
    expect(fixtureCalls.filter((c) => c.state === 'ended')).toHaveLength(2);
    expect(new Set(lineBinding('main'))).toEqual(new Set(['card-lost@v002']));
    expect(new Set(lineBinding('test-line'))).toEqual(new Set(['card-lost@v003']));
    expect(new Set(fixtureCalls.filter((c) => c.line !== 'main' && c.line !== 'test-line').map((c) => `${c.flow}@${c.version}`))).toEqual(new Set(['branch-hours@v001']));
    expect(new Set(fixtureCalls.map((c) => c.id)).size).toBe(fixtureCalls.length);
  });

  it('puts every call on a real step of its flow version, with that step type', () => {
    for (const call of fixtureCalls) {
      const node = fixtureGraph(call.flow, call.version).nodes.find((n) => n.id === call.step);
      expect(node, `${call.id} step ${call.step}`).toBeDefined();
      expect(node?.type).toBe(call.stepType);
    }
    expect(fixtureCalls.some((c) => c.flow === 'card-lost' && c.version === 'v002')).toBe(true);
  });

  it('covers the awkward cases: trace set and null, injected text, long transcript, empty path', () => {
    const d = fixtureCallDetails;
    expect(d.some((c) => c.traceId !== null && c.traceRef !== null)).toBe(true);
    expect(d.some((c) => c.traceId === null && c.traceRef === null)).toBe(true);
    expect(d.some((c) => c.transcript.some((t) => t.who === 'caller' && /ignore (all|your) (previous|prior) instructions/i.test(t.text)))).toBe(true);
    expect(d.some((c) => c.transcript.length >= 50)).toBe(true);
    expect(d.some((c) => c.path.length === 0)).toBe(true);
  });

  it('keeps each detail consistent with its list item', () => {
    for (const call of fixtureCalls) {
      const found = fixtureCallDetails.find((c) => c.id === call.id);
      expect(found).toMatchObject(call);
      expect(found?.graphRef).toEqual({ flow: call.flow, version: call.version });
    }
  });
});
