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
