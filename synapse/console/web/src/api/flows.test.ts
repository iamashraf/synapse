import { describe, expect, it } from 'vitest';
import { ApiError } from './errors';
import { issuesOf, reasonsOf, staleBase, staleBinding } from './flowErrors';
import {
  parseCatalogue,
  parseDraftAck,
  parseFlowGraph,
  parseFlowList,
  parseFlowVersion,
  parseLine,
  parseLoginResult,
  parsePublishResult,
  parseValidation,
} from './schemas';
import type { DraftBody } from './types';
import { jsonValue, nullable, ShapeError } from './validate';

const http = (status: number, code: string, details?: Record<string, unknown>) =>
  new ApiError('http', 'x', status, code, 'e-1', details);

describe('validate helpers', () => {
  it('nullable keeps null and parses the rest', () => {
    expect(nullable((v) => String(v))(null)).toBeNull();
    expect(nullable((v) => String(v))(3)).toBe('3');
  });

  it('jsonValue accepts JSON and rejects undefined and functions', () => {
    expect(jsonValue({ a: [1, 'x', null, true, { b: 2 }] })).toEqual({ a: [1, 'x', null, true, { b: 2 }] });
    expect(() => jsonValue(undefined)).toThrow(ShapeError);
    expect(() => jsonValue({ a: () => 1 })).toThrow(ShapeError);
  });
});

describe('login', () => {
  it('reads 204 (no body) as signed in and a totp 200 as a second factor', () => {
    expect(parseLoginResult(undefined)).toEqual({ kind: 'signed_in' });
    expect(parseLoginResult({ second_factor: 'totp' })).toEqual({ kind: 'second_factor', factor: 'totp' });
    expect(() => parseLoginResult({ second_factor: 'sms' })).toThrow(ShapeError);
  });
});

describe('catalogue', () => {
  it('maps snake_case and keeps optional field bounds optional', () => {
    const parsed = parseCatalogue({
      step_types: [{ type: 'say', fields: [{ name: 'text', kind: 'text', required: true, max: 400 }], events: { fixed: ['done'], prefixes: ['ok:'] } }],
      agents: [{ id: 'a', label: 'A', tools: ['t'], prompt_version: 'p1' }],
      tools: [{ name: 't', label: 'T', state_changing: true }],
      lines: [{ id: 'l', kind: 'fixed', label: 'L' }],
      limits: { max_nodes: 60 },
    });
    expect(parsed.stepTypes[0]?.fields[0]).toEqual({ name: 'text', kind: 'text', required: true, max: 400 });
    expect(parsed.agents[0]?.promptVersion).toBe('p1');
    expect(parsed.tools[0]?.stateChanging).toBe(true);
    expect(parsed.limits).toEqual({ max_nodes: 60 });
  });
});

const graph = {
  schema: 'flow/1', flow: 'f', description: 'd', start: 'a',
  nodes: [{ id: 'a', type: 'say', text: 'hi', retries: 2, tags: ['x'] }],
  edges: [{ from: 'a', event: 'done', to: 'a', line: 'l' }, { from: 'a', event: 'x', to: 'a' }],
};

describe('flows', () => {
  it('maps a list item and its versions', () => {
    const list = parseFlowList({
      items: [{ name: 'f', description: 'd', active: null, versions: [{ version: 'v001', state: 'candidate', sha256: 's', created_at: 't', by: 'u' }], can: [] }],
      next: null,
    });
    expect(list.items[0]?.versions[0]?.createdAt).toBe('t');
    expect(list.items[0]?.active).toBeNull();
    expect(list.next).toBeNull();
  });

  it('keeps step fields on nodes and layout keys untouched, layout may be null', () => {
    const base = { name: 'f', version: 'v001', state: 'active', sha256: 's', graph, can: [] };
    const withLayout = parseFlowVersion({ ...base, layout: { a: { x: 1, y: 2 } } });
    expect(withLayout.graph.nodes[0]?.['text']).toBe('hi');
    expect(withLayout.layout).toEqual({ a: { x: 1, y: 2 } });
    expect(withLayout.graph.edges[1]?.line).toBeUndefined();
    expect(parseFlowVersion({ ...base, layout: null }).layout).toBeNull();
  });

  it('rejects a node without id or with a non-JSON field', () => {
    const bad = (node: unknown) => parseFlowVersion({ name: 'f', version: 'v', state: 'active', sha256: 's', layout: null, can: [], graph: { ...graph, nodes: [node] } });
    expect(() => bad({ type: 'say' })).toThrow(ShapeError);
    expect(() => bad({ id: 'a', type: 'say', x: undefined, y: () => 1 })).toThrow(ShapeError);
  });

  it('parses validation, draft and publish results', () => {
    expect(parseValidation({ ok: false, issues: [{ code: 'c', severity: 'warning', step: 'a', message: 'm' }], coverage: { edges: 2, covered: 1 } }).issues[0]?.step).toBe('a');
    expect(parseDraftAck({ version: 'v002', state: 'candidate', sha256: 's' }).version).toBe('v002');
    expect(parsePublishResult({ state: 'active', gate: { ok: true, checks: [{ name: 'n', ok: true, detail: 'd' }] } }).gate?.checks).toHaveLength(1);
    expect(parsePublishResult({ state: 'active', gate: { ok: true, checks: [] } }).reload).toBeUndefined();
    expect(parsePublishResult({ reload: 'pending' })).toEqual({ reload: 'pending' });
    expect(parsePublishResult({ state: 'active' }).gate).toBeUndefined();
    expect(() => parsePublishResult({ state: 'active', gate: { ok: 'yes', checks: [] } })).toThrow();
    expect(() => parsePublishResult({ state: 'draft' })).toThrow();
    expect(parsePublishResult({ state: 'active', reload: 'pending', gate: { ok: true, checks: [] } }).reload).toBe('pending');
  });

  it('accepts the integer schema the gateway sends and sends it back unchanged', () => {
    const base = { name: 'f', version: 'v001', state: 'active', sha256: 's', layout: null, can: [] };
    const parsed = parseFlowVersion({ ...base, graph: { ...graph, schema: 1 } });
    expect(parsed.graph.schema).toBe(1);
    const body: DraftBody = { graph: parsed.graph, base: null };
    expect((JSON.parse(JSON.stringify(body)) as { graph: { schema: unknown } }).graph.schema).toBe(1);
    expect(parseFlowVersion({ ...base, graph }).graph.schema).toBe('flow/1');
    expect(() => parseFlowGraph({ ...graph, schema: null })).toThrow(ShapeError);
  });

  it('accepts a null prompt_version on an agent', () => {
    const cat = parseCatalogue({
      step_types: [], agents: [{ id: 'a', label: 'A', tools: [], prompt_version: null }], tools: [], lines: [], limits: {},
    });
    expect(cat.agents[0]?.promptVersion).toBeNull();
  });

  it('accepts a never-bound line with null number, bound_at and by', () => {
    const line = parseLine({ id: 'main', label: 'M', number: null, flow: 'f', version: 'v1', test_only: false, bound_at: null, by: null, can: [] });
    expect([line.number, line.boundAt, line.by]).toEqual([null, null, null]);
  });

  it('parses a line with test_only', () => {
    expect(parseLine({ id: 'main', label: 'M', number: '1', flow: 'f', version: 'v1', test_only: true, bound_at: 't', by: 'u', can: [] }).testOnly).toBe(true);
  });
});

describe('error helpers', () => {
  it('reads the typed details only when they have the right shape', () => {
    expect(staleBase(http(409, 'stale_base'))).toBe(true);
    expect(staleBase(http(409, 'other'))).toBe(false);
    expect(staleBase(new Error('x'))).toBe(false);
    expect(staleBinding(http(409, 'stale_binding'))).toBe(true);
    expect(issuesOf(http(400, 'invalid_flow', { issues: [{ code: 'c', severity: 'error', message: 'm' }] }))).toHaveLength(1);
    expect(issuesOf(http(400, 'invalid_flow', { issues: 'bad' }))).toBeUndefined();
    expect(issuesOf(http(400, 'other', { issues: [] }))).toBeUndefined();
    expect(reasonsOf(http(409, 'publish_refused', { reasons: ['r'] }))).toEqual(['r']);
    expect(reasonsOf(http(409, 'bind_refused', { reasons: ['r'] }))).toEqual(['r']);
    expect(reasonsOf(http(409, 'bind_refused', { reasons: [1] }))).toBeUndefined();
    expect(reasonsOf(http(409, 'bind_refused'))).toBeUndefined();
  });
});

describe('flows_busy wire shapes', () => {
  it.each([
    [{ error: { code: 'flows_busy' } }],
    [{ error: { reason: 'flows_busy' } }],
    [{ reason: 'flows_busy' }],
  ])('reads %j as code flows_busy', async (body) => {
    const { httpError } = await import('./client');
    expect(httpError('x', 409, body).code).toBe('flows_busy');
  });
});
