import { describe, expect, it } from 'vitest';
import { ApiError } from '@/api';
import { messages } from '../messages';
import { publishProblem } from './publishProblem';

const p = messages.publish.problem;
const err = (status: number, code: string, kind: 'http' | 'network' | 'timeout' = 'http') => new ApiError(kind, 'raw server text', status, code, 'e-1');

describe('publishProblem', () => {
  it.each([
    [409, 'publish_refused', p.refused.title],
    [409, 'sha_mismatch', p.changed.title],
    [409, 'flows_busy', p.flowsBusy.title],
    [404, 'x', p.notFound.title],
    [403, 'csrf_invalid', p.csrf.title],
    [401, 'x', p.signedOut.title],
    [429, 'x', p.busy.title],
    [503, 'not_configured', p.notConfigured.title],
    [503, 'x', p.down.title],
    [500, 'x', p.other.title],
  ])('%i %s', (status, code, title) => {
    const found = publishProblem(err(status, code));
    expect(found.title).toBe(title);
    expect(JSON.stringify(found)).not.toContain('raw server text');
  });
  it('graph_engine_off: the gate\'s sentence word for word under our lead; without it, the reason by label', () => {
    const gate = 'The gate refused this version: this flow uses typed state, set, when or a call step. Only the graph engine can run these, and it is off: FLOW_EXEC is not set to graph.';
    const found = publishProblem(new ApiError('http', 'x', 409, 'publish_refused', 'e-1', { reasons: ['graph_engine_off'] }, gate));
    expect(found.title).toBe(p.engineOff.title);
    expect(found.gate).toBe(gate);
    const bare = publishProblem(new ApiError('http', 'x', 409, 'publish_refused', 'e-1', { reasons: ['graph_engine_off'] }));
    expect(bare.title).toBe(p.refused.title);
    expect(bare.reasons).toEqual(['graph_engine_off']);
  });
  it('a timeout', () => { expect(publishProblem(err(0, 'timeout', 'timeout')).title).toBe(p.network.title); });
  it('an unknown error is "something went wrong"', () => { expect(publishProblem('boom').title).toBe(p.other.title); });
});
