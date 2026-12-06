import { beforeEach, describe, expect, it } from 'vitest';
import { request } from '../client';
import { endpoints } from '../endpoints';
import { issuesOf, reasonsOf, staleBase, staleBinding } from '../flowErrors';
import type { FlowGraph } from '../types';
import { setFixtureUser } from './control';
import { fixtureGraph, fixtureValidate, longGraph } from './data';
import { lostCardV4, lostCardV5 } from './lostCardLine';

const catchError = async (run: Promise<unknown>) => {
  try {
    await run;
  } catch (error) {
    return error;
  }
  throw new Error('expected a rejection');
};

const withNode = (graph: FlowGraph, node: FlowGraph['nodes'][number]): FlowGraph => ({ ...graph, nodes: [...graph.nodes, node] });

describe('flow fixtures', () => {
  beforeEach(() => {
    setFixtureUser('admin');
  });

  it('serves lost_card_line v004 and v005 as the real graphs', () => {
    expect(lostCardV5.nodes.map((n) => n.id)).toEqual(['front', 'lost_card', 'freeze_confirm', 'order_confirm', 'freeze', 'human', 'bye']);
    expect(lostCardV5.edges).toHaveLength(23);
    expect(lostCardV4.nodes).toHaveLength(6);
    expect(lostCardV4.edges).toHaveLength(17);
    expect(lostCardV5.edges.find((e) => e.from === 'lost_card' && e.event === 'handoff_front_door')?.line).toBe('BACK_AT_MENU');
    expect(fixtureValidate(lostCardV5).issues).toEqual([]);
  });

  it('logs in with 204, refuses bad credentials with 401', async () => {
    expect(await request(endpoints.login, { body: { username: 'ari', password: 'ok' } })).toEqual({ kind: 'signed_in' });
    await expect(request(endpoints.login, { body: { username: 'ari', password: 'wrong' } })).rejects.toMatchObject({ status: 401, code: 'invalid_credentials' });
    await request(endpoints.logout);
  });

  it('lists the flows with the version states the screens need', async () => {
    const { items } = await request(endpoints.flows);
    const states = Object.fromEntries(items.map((f) => [f.name, f.versions.map((v) => v.state)]));
    expect(states).toEqual({
      'card-lost': ['retired', 'active', 'candidate'],
      'branch-hours': ['candidate'],
      'dispute-intake': ['rejected', 'candidate'],
      'long-names': ['candidate'],
      lost_card_line: ['active', 'candidate'],
      main_line: ['candidate'],
      dispute_line: ['active'],
      card_state: ['candidate'],
    });
    expect(items[0]?.active).toBe('v002');
  });

  it('serves an 8-step graph with a layout, a null layout, and a 40-step graph', async () => {
    const active = await request(endpoints.flowVersion, { params: { name: 'card-lost', version: 'v002' } });
    expect(active.graph.nodes).toHaveLength(8);
    expect(active.layout).not.toBeNull();
    expect((await request(endpoints.flowVersion, { params: { name: 'card-lost', version: 'v003' } })).layout).toBeNull();
    expect(longGraph().nodes).toHaveLength(40);
    expect(longGraph()).toEqual(longGraph());
    await expect(request(endpoints.flowVersion, { params: { name: 'card-lost', version: 'v009' } })).rejects.toMatchObject({ status: 404 });
  });

  it('every edge line value is a catalogue line', async () => {
    const { lines } = await request(endpoints.catalogue);
    const ids = lines.map((l) => l.id);
    for (const edge of fixtureGraph('card-lost').edges) if (edge.line !== undefined) expect(ids).toContain(edge.line);
    expect(new Set(lines.map((l) => l.kind))).toEqual(new Set(['fixed', 'built']));
  });

  it('validates: ok with coverage, then an error on a node, an error on an edge and a warning', async () => {
    const good = await request(endpoints.validateFlow, { body: { graph: fixtureGraph('card-lost') } });
    expect(good).toMatchObject({ ok: true, issues: [], coverage: { edges: 10, covered: 10 } });
    const bad = withNode(fixtureGraph('card-lost'), { id: 'x', type: 'action' });
    const broken: FlowGraph = { ...bad, edges: [...bad.edges, { from: 'greet', event: 'nope', to: 'finish' }] };
    const result = await request(endpoints.validateFlow, { body: { graph: broken } });
    expect(result.ok).toBe(false);
    expect(result.issues.map((i) => [i.severity, i.step, i.event])).toEqual([
      ['error', 'x', undefined],
      ['error', 'greet', 'nope'],
      ['warning', 'x', undefined],
    ]);
    expect(result.coverage).toEqual({ edges: 11, covered: 10 });
  });

  it('drafts: 201 on the latest base, stale_base on an older one, invalid_flow with issues', async () => {
    const graph = fixtureGraph('card-lost');
    const params = { name: 'card-lost' };
    expect(await request(endpoints.createDraft, { params, body: { graph, base: { version: 'v003', sha256: 'x' } } })).toMatchObject({ version: 'v004', state: 'candidate' });
    expect(await request(endpoints.createDraft, { params: { name: 'new-flow' }, body: { graph, base: null } })).toMatchObject({ version: 'v001' });
    const stale = await catchError(request(endpoints.createDraft, { params, body: { graph, base: { version: 'v002', sha256: 'x' } } }));
    expect(staleBase(stale)).toBe(true);
    const invalid = await catchError(request(endpoints.createDraft, { params, body: { graph: withNode(graph, { id: 'x', type: 'action' }), base: null } }));
    expect(issuesOf(invalid)?.[0]).toMatchObject({ severity: 'error', step: 'x' });
  });

  it('a saved draft is listed and readable, and the next save must base on it', async () => {
    const graph = fixtureGraph('card-lost');
    const params = { name: 'card-lost' };
    const ack = await request(endpoints.createDraft, { params, body: { graph, base: { version: 'v003', sha256: 'x' } } });
    expect(ack.version).toBe('v004');
    const list = await request(endpoints.flows);
    expect(list.items.find((f) => f.name === 'card-lost')?.versions.map((v) => v.version)).toContain('v004');
    expect((await request(endpoints.flowVersion, { params: { ...params, version: 'v004' } })).sha256).toBe(ack.sha256);
    expect(staleBase(await catchError(request(endpoints.createDraft, { params, body: { graph, base: { version: 'v003', sha256: 'x' } } })))).toBe(true);
  });

  it('the unavailable scenario answers 503 not_configured on the save and validate routes', async () => {
    const graph = fixtureGraph('card-lost');
    const saved = await catchError(request(endpoints.createDraft, { params: { name: 'card-lost' }, body: { graph, base: null }, scenario: 'unavailable' }));
    expect(saved).toMatchObject({ status: 503, code: 'not_configured' });
    expect(await catchError(request(endpoints.validateFlow, { body: { graph }, scenario: 'unavailable' }))).toMatchObject({ status: 503 });
  });

  it('publish: gate with the 3 ok checks the gateway names, publish_refused with reasons for the marked version, reject ok', async () => {
    const ok = await request(endpoints.publishVersion, { params: { name: 'card-lost', version: 'v003' }, body: { sha256: 'x' } });
    expect(ok.gate?.checks.map((c) => c.name)).toEqual(['validation', 'prompts_active', 'walk']);
    expect(ok.gate?.checks.every((c) => c.ok)).toBe(true);
    const refused = await catchError(request(endpoints.publishVersion, { params: { name: 'dispute-intake', version: 'v002' }, body: { sha256: 'x' } }));
    expect(reasonsOf(refused)).toEqual(['validation_failed']);
    await request(endpoints.rejectVersion, { params: { name: 'card-lost', version: 'v003' }, body: { reason: 'no' } });
  });

  it('lines: bound lines, bind ok, stale_binding, bind_refused', async () => {
    const { items } = await request(endpoints.lines);
    expect(items.map((l) => [l.id, l.flow, l.version, l.testOnly])).toEqual([
      ['main', 'card-lost', 'v002', false],
      ['test-line', 'card-lost', 'v003', true],
      ['branch', 'branch-hours', 'v001', false],
      ['long-line', 'long-names', 'v001', true],
      ['de-line', 'long-names', 'v001', true],
      ['lost-card', 'lost_card_line', 'v004', true],
    ]);
    const params = { id: 'main' };
    const expected = { flow: 'card-lost', version: 'v002' };
    expect((await request(endpoints.bindLine, { params, body: { flow: 'card-lost', version: 'v001', expected } })).version).toBe('v001');
    expect(staleBinding(await catchError(request(endpoints.bindLine, { params, body: { flow: 'card-lost', version: 'v001', expected } })))).toBe(true);
    const refused = await catchError(request(endpoints.bindLine, { params, body: { flow: 'dispute-intake', version: 'v002', expected: { flow: 'card-lost', version: 'v001' } } }));
    expect(reasonsOf(refused)).toEqual(['version_candidate', 'version_unverified']);
  });

  it('shows the existing scenarios on the new GET routes, and keeps roles out', async () => {
    for (const call of [
      (scenario: 'error' | 'forbidden') => request(endpoints.catalogue, { scenario }),
      (scenario: 'error' | 'forbidden') => request(endpoints.flows, { scenario }),
      (scenario: 'error' | 'forbidden') => request(endpoints.lines, { scenario }),
    ]) {
      await expect(call('error')).rejects.toMatchObject({ status: 500 });
      await expect(call('forbidden')).rejects.toMatchObject({ status: 403 });
    }
    expect((await request(endpoints.flows, { scenario: 'empty' })).items).toEqual([]);
    expect((await request(endpoints.lines, { scenario: 'empty' })).items).toEqual([]);
    expect((await request(endpoints.catalogue, { scenario: 'empty' })).stepTypes).toEqual([]);
    setFixtureUser('supervisor');
    expect((await request(endpoints.flows)).items[0]?.can).toEqual(['flows.read']);
    await expect(request(endpoints.validateFlow, { body: { graph: fixtureGraph('card-lost') } })).rejects.toMatchObject({ status: 403 });
    await expect(request(endpoints.bindLine, { params: { id: 'main' }, body: { flow: 'a', version: 'b', expected: { flow: 'a', version: 'b' } } })).rejects.toMatchObject({ status: 403 });
    setFixtureUser('agent');
    await expect(request(endpoints.lines)).rejects.toMatchObject({ status: 403 });
  });
});
