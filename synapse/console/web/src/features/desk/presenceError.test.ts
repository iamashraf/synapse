import { describe, expect, it } from 'vitest';
import { ApiError } from '@/api';
import { presenceNotice } from './presenceError';

const http = (status: number) => new ApiError('http', 'x', status);
const ctx = { onCall: false, failures: 1, isAgent: true };

describe('presenceNotice', () => {
  it('never tells a non-agent to tell a supervisor, even after many failures', () => {
    for (const isAgent of [false]) expect(presenceNotice(http(503), { ...ctx, failures: 5, isAgent }).body).not.toContain('supervisor');
    expect(presenceNotice(http(503), { ...ctx, failures: 5 }).body).toContain('tell your supervisor');
    expect(presenceNotice(http(503), ctx).body).not.toContain('supervisor');
  });
  it('maps 401, 403 and 429', () => {
    expect(presenceNotice(http(401), ctx).title).toBe('Your session ended. Sign in again.');
    expect(presenceNotice(http(403), ctx).title).toBe('Your role cannot use the desk.');
    expect(presenceNotice(http(429), ctx).title).toBe('Too many changes. Wait a moment and try again.');
  });
  it('separates a call from other 422s and the network from 5xx', () => {
    expect(presenceNotice(http(422), { ...ctx, onCall: true }).title).toBe('You cannot change your status during a call.');
    expect(presenceNotice(http(422), ctx).title).toBe('That status change is not allowed right now.');
    expect(presenceNotice(new ApiError('network', 'x'), ctx).title).toBe('The status service is not reachable. Try again in a moment.');
  });
});
