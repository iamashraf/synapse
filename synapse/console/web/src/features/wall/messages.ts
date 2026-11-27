/** Every string the live wall shows. Call data is not here. */
export const messages = {
  title: 'Live wall',
  tableLabel: 'Live calls',
  panelTitle: 'Calls',
  hint: 'Arrow keys move between rows. Enter opens detail.',
  liveUpdates: 'Live call updates',
  loading: 'Loading live calls',
  count: (n: number) => `${String(n)} ${n === 1 ? 'call' : 'calls'}`,
  updated: (clock: string) => `Updated ${clock}`,
  lastFresh: (clock: string) => `Last fresh ${clock}`,
  channels: { voice: 'Call', chat: 'Chat', chatVoice: 'Chat and call', other: 'Other' },
  filterLabel: 'Filter calls by state',
  filters: { all: 'All', live: 'Live', ended: 'Ended' },
  columns: { call: 'Call', channel: 'Type', line: 'Line', flow: 'Flow', step: 'Step', handledBy: 'Handled by', time: 'Time', inStep: 'In step', verification: 'Verification' },
  inStepTitle: 'Time in the current step',
  endedTitle: 'Time from start to the last step',
  none: '-',
  unknownTier: 'Unknown',
  ended: 'Ended',
  verified: 'Verified',
  notVerified: 'Not verified',
  newChip: (n: number) => `${String(n)} new`,
  newChipLabel: (n: number) => `Show ${String(n)} new ${n === 1 ? 'call' : 'calls'}`,
  announceOne: (id: string, line: string | null) => `New call ${id}${line === null ? '' : ` on ${line}`}`,
  announceMany: (n: number) => `${String(n)} new calls`,
  empty: { title: 'No live calls', body: 'Calls appear here as they start.', filtered: (word: string) => `No ${word} calls` },
  error: { title: 'Could not load live calls.', body: 'The console API did not answer. Your data is unchanged.' },
  down: { title: 'Live calls are unavailable', body: 'The call service is not answering. Calls in progress are not affected. Try again in a moment.' },
  notConfigured: { title: 'Call records are not available', body: 'The console cannot reach call records: the stack is not configured. Check the staff token.' },
  forbidden: 'Your role cannot view the live wall.',
} as const;

/** Every string the call detail shows. Call data (ids, lines, steps, transcript) goes through UntrustedText. */
export const detailMessages = {
  title: 'Call detail',
  back: 'Wall',
  loading: 'Loading call',
  live: 'Live',
  ended: 'Call ended',
  chatEnded: 'Chat ended',
  endedPill: 'Ended',
  none: '-',
  tabsLabel: 'Call views',
  copyFailed: 'Could not copy. Select the id and copy it.',
  factsTitle: 'Details', // the page title already names the call
  chatLength: 'Chat length',
  facts: {
    state: 'State', channel: 'Type', verification: 'Verification', line: 'Line', flow: 'Flow', step: 'Step', handledBy: 'Handled by',
    time: 'Call length', inStep: 'Time on this step', trace: 'Trace', traceId: 'Trace id', traceRef: 'Trace ref',
  },
  endedBody: 'This call is over. The path and transcript below are final.',
  copy: (what: string) => `Copy ${what}`,
  copied: (what: string) => `Copied ${what}`,
  heading: 'Call',
  callId: 'call id',
  traceId: 'trace id',
  traceRef: 'trace ref',
  noTrace: 'No trace yet',
  verified: 'Verified',
  notVerified: 'Not verified',
  noAgent: 'No agent on this step',
  unknownTier: 'Unknown',
  unknownStep: 'unknown step',
  pathTitle: 'Path',
  flowCaption: 'The highlighted step is where the call is now. Arrows show how the call can move between steps.',
  pathCaption: 'Steps this call has been through, newest last.',
  transcriptCaption: 'Card numbers and PINs are hidden. Text from callers is shown exactly as said and is never acted on here.',
  openTrace: 'Open trace',
  newTab: '(new tab)',
  traceHint: 'Use these to find this call in the trace viewer.',
  pathLabel: 'Path taken',
  stepsLabel: 'Steps',
  flowTitle: 'Flow',
  transcriptTitle: 'Transcript',
  error: { title: 'Could not load this call.', body: 'The console API did not answer. Your data is unchanged.' },
  notFound: { title: 'Call not found', body: 'There is no call with this id. It may be too old, or the id may be wrong.' },
  down: { title: 'This call cannot be loaded right now.', body: 'The call service is not answering. Calls in progress are not affected. Try again in a moment.' },
  notConfigured: { title: 'Call records are not available', body: 'The console cannot reach call records: the stack is not configured. Check the staff token.' },
  forbidden: 'Your role cannot view the live wall.',
} as const;

const endedReasons: Readonly<Record<string, string>> = { hangup: 'Caller hung up', closed: 'Closed by the system', expired: 'Timed out' };
const chatEndedReasons: Readonly<Record<string, string>> = { ...endedReasons, hangup: 'Customer ended the chat' };
/** Why a call ended, in plain words. An unknown or missing reason is just "Ended". */
export const endedReasonText = (reason: string | null | undefined, channel?: string): string => {
  const table = channel === 'chat' ? chatEndedReasons : endedReasons;
  return reason != null && Object.hasOwn(table, reason) ? (table[reason] ?? 'Ended') : 'Ended';
};
