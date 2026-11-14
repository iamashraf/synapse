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
  it('a timeout', () => { expect(publishProblem(err(0, 'timeout', 'timeout')).title).toBe(p.network.title); });
  it('an unknown error is "something went wrong"', () => { expect(publishProblem('boom').title).toBe(p.other.title); });
});
