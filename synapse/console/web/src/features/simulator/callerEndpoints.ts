/** Paths of the console's simulator routes (/api/sim/*, which relay to the gateway caller routes). Change them here and nowhere else. */
const sim = '/api/sim/calls';
const one = (callId: string) => `${sim}/${encodeURIComponent(callId)}`;

export const callerEndpoints = {
  create: sim,
  send: (callId: string) => `${one(callId)}/messages`,
  stream: (callId: string) => `${one(callId)}/stream`,
  end: (callId: string) => `${one(callId)}/end`,
  /** Voice keypad: PIN and card last 4. */
  verify: (callId: string) => `${one(callId)}/verify`,
  /** Chat verify, step 1 (date of birth) and step 2 (the one-time code). */
  verifyStart: (callId: string) => `${one(callId)}/verify/start`,
  verifyCode: (callId: string) => `${one(callId)}/verify/code`,
  /** Demo seed only: the test callers' ids. 404 when the demo is off. */
  demoCallers: '/api/demo/simulator',
  voiceLeg: (callId: string) => `${one(callId)}/voice-leg`,
} as const;

/** Sent on every call after create. Kept in memory only, never in a URL. */
export const KEYPAD_HEADER = 'X-Keypad-Token';
