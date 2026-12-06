/** Every visible string of the actions panel. No em dashes. */
export const ACTIONS = ['request_freeze', 'confirm_freeze', 'freeze_card', 'request_order_card', 'confirm_order_card', 'order_card'] as const;
export type ActionName = (typeof ACTIONS)[number];

export const actionMessages = {
  title: 'Account actions',
  loading: 'Loading actions',
  empty: 'No account actions on this call',
  forbidden: 'Actions are visible to supervisors.',
  errorTitle: 'Actions are not available',
  errorBody: 'The actions could not be read. The call itself is not affected.',
  footer: 'Recorded by call-state when each act ran. Not a live card status.',
  truncated: 'Showing the first 100.',
  columns: { time: 'Time', action: 'Action', outcome: 'Outcome' },
  labels: {
    request_freeze: 'Freeze read back',
    confirm_freeze: 'Caller confirmed the freeze',
    freeze_card: 'Card frozen',
    request_order_card: 'Replacement read back',
    confirm_order_card: 'Caller confirmed the replacement',
    order_card: 'Replacement ordered',
  } satisfies Record<ActionName, string>,
  outcomes: { done: 'Done', refused: 'Refused' },
} as const;

export const REFUSAL_ACTIONS = ['chat_verify_start', 'otp_verify', 'dob_verify', 'verify', 'voice_verify', 'handoff', 'tool_refused', 'guard_lock'] as const;
export type RefusalAction = (typeof REFUSAL_ACTIONS)[number];

export const refusalMessages = {
  title: 'Refused attempts',
  loading: 'Loading refused attempts',
  empty: 'No refused attempts on this call',
  forbidden: 'Refused attempts are visible to supervisors.',
  errorTitle: 'Refused attempts are not available',
  errorBody: 'The refused attempts could not be read. The call itself is not affected.',
  footer: 'Recorded by call-state. What the caller typed is never kept.',
  columns: { time: 'Time', action: 'Attempt', outcome: 'Outcome' },
  labels: {
    chat_verify_start: 'Chat identity check',
    otp_verify: 'One-time code',
    dob_verify: 'Date of birth',
    verify: 'Keypad PIN',
    voice_verify: 'Voice match',
    handoff: 'Hand-off to a specialist',
    tool_refused: 'Tool refused by the AI worker', // a tool outside the step, or any tool on a locked call
    guard_lock: 'Flagged message, call locked', // the guard's text screen flagged a message: no state-changing act for the rest of the call
  } satisfies Record<RefusalAction, string>,
  refused: 'Refused',
  unknownTime: 'Unknown',
} as const;
