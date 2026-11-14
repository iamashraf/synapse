/** Paths of the gateway caller routes (demo-2 chat contract). Change them here and nowhere else. */
export const callerEndpoints = {
  create: '/calls',
  send: (callId: string) => `/calls/${callId}/messages`,
  stream: (callId: string) => `/calls/${callId}/chat/stream`,
  end: (callId: string) => `/calls/${callId}/end`,
  verify: (callId: string) => `/calls/${callId}/verify`,
  /** Demo seed only: the test callers' ids. 404 when the demo is off. */
  demoCallers: '/api/demo/simulator',
  /** In the contract but not wired: livekit-client is not installed. */
  voiceLeg: (callId: string) => `/calls/${callId}/voice-leg`,
} as const;

/** Sent on every call after create. Kept in memory only, never in a URL. */
export const KEYPAD_HEADER = 'X-Keypad-Token';
