import { describe, expect, it } from 'vitest';
import { ApiError } from '@/api';
import { bindProblem } from './bindProblem';
import { messages } from './messages';

const p = messages.problem;
const err = (status: number, code: string, kind: 'http' | 'network' | 'timeout' = 'http') => new ApiError(kind, 'raw server text', status, code, 'e-1');

describe('bindProblem', () => {
  it.each([
    [409, 'flows_busy', p.flowsBusy.title],
    [404, 'not_found', p.notFound.title],
    [400, 'invalid', p.invalid.title],
    [403, 'csrf_invalid', p.csrf.title],
    [401, 'x', p.signedOut.title],
    [429, 'x', p.busy.title],
    [503, 'not_configured', p.notConfigured.title],
    [503, 'x', p.down.title],
    [500, 'x', p.other.title],
  ])('%i %s', (status, code, title) => {
    const found = bindProblem(err(status, code));
    expect(found.title).toBe(title);
    expect(JSON.stringify(found)).not.toContain('raw server text');
  });
  it('a bind_refused is a refusal with reasons', () => { expect(bindProblem(err(409, 'bind_refused')).kind).toBe('refused'); });
  it('a network failure', () => { expect(bindProblem(err(0, 'network', 'network')).title).toBe(p.network.title); });
  it('an unknown error is "something went wrong"', () => { expect(bindProblem(new Error('boom')).title).toBe(p.other.title); });
});
