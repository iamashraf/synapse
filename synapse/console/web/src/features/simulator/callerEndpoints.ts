/**
 * ASSUMED endpoint names. Gateway 42 owes the real ones; change them here and nowhere else.
 * Not yet called by any code: the real transport is a stub (see realCaller.ts).
 */
export const callerEndpoints = {
  create: (channel: 'call' | 'chat') => ({ method: 'POST', path: '/calls', body: { channel } }),
  token: (callId: string) => ({ method: 'GET', path: `/calls/${callId}/token` }),
  verify: (callId: string) => ({ method: 'POST', path: `/calls/${callId}/verify` }),
} as const;
