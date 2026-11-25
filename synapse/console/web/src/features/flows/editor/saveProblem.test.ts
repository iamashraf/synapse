import { describe, expect, it } from 'vitest';
import { ApiError } from '@/api';
import { saveProblem } from './saveProblem';

const http = (status: number, code: string, details?: Record<string, unknown>) => new ApiError('http', 'x', status, code, 'e-1', details);

describe('saveProblem', () => {
  it('maps stale_base to a stale problem that offers a reload', () => {
    expect(saveProblem(http(409, 'stale_base'))).toMatchObject({ kind: 'stale', ref: 'e-1' });
  });

  it('maps flows_busy to a retry sentence, not stale', () => {
    const problem = saveProblem(http(409, 'flows_busy'));
    expect(problem.kind).toBe('other');
    expect(`${problem.title} ${problem.body}`).toMatch(/Someone else is changing the flows.*Try again in a moment.*edits are still here/);
  });

  it.each([400, 409])('maps a %i invalid_flow to its issues', (status) => {
    const issues = [{ code: 'c', severity: 'error', message: 'm' }];
    expect(saveProblem(http(status, 'invalid_flow', { issues }))).toMatchObject({ kind: 'invalid', issues });
  });

  it('keeps invalid_flow with a bad details shape as invalid without issues', () => {
    const problem = saveProblem(http(400, 'invalid_flow', { issues: 'bad' }));
    expect(problem.kind).toBe('invalid');
    expect(problem.issues).toBeUndefined();
  });

  it.each([
    [403, 'csrf_invalid', /session check/],
    [403, 'forbidden', /administrator/],
    [401, 'unauthenticated', /signed out/],
    [429, 'rate_limited', /Too many/],
    [503, 'not_configured', /not configured/],
    [503, 'dependency_down', /not responding/],
    [500, 'internal', /The server did not complete the change/],
  ])('maps %i %s to plain words that never say saved', (status, code, text) => {
    const problem = saveProblem(http(status, code));
    expect(`${problem.title} ${problem.body}`).toMatch(text);
    expect(problem.title).toMatch(/^Not saved/);
    expect(problem.ref).toBe('e-1');
  });

  it('maps a network failure and a non-API error', () => {
    expect(saveProblem(new ApiError('network', 'x')).title).toMatch(/did not answer/);
    expect(saveProblem(new Error('boom')).title).toMatch(/The server did not complete the change/);
  });
});
