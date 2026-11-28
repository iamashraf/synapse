import type { DISPOSITIONS } from './myCalls';

/** Every visible string of the My calls page. */
export const m = {
  title: 'My calls',
  intro: 'Calls and chats you handled, newest first. Only your own. Read only.',
  tableLabel: 'Calls you handled',
  loading: 'Loading your calls',
  columns: { at: 'When', call: 'Call', channel: 'Channel', line: 'Line', length: 'Length', ended: 'How it ended', summary: 'Summary' },
  channel: { voice: 'Voice', chat: 'Chat' },
  callLabel: (tail: string) => `Call ending ${tail}`,
  noLine: 'None',
  unknownTime: 'Unknown',
  live: 'In progress',
  noLength: '-',
  ended: {
    resolved: 'Resolved', callback_needed: 'Callback needed', transferred: 'Transferred', no_answer: 'No answer',
  } satisfies Record<(typeof DISPOSITIONS)[number], string>,
  transferredTo: (name: string) => `Transferred to ${name}`,
  takenOver: 'Taken over by a supervisor',
  notConnected: 'Not connected: back to the queue',
  notRecorded: 'Not recorded',
  summary: { yes: 'Sent with the offer', no: 'None' },
  empty: { title: 'No handled calls yet', body: 'A call or chat shows here once you accept it from the desk.' },
  error: { title: 'Could not load your calls.', body: 'The desk service did not answer. Nothing was changed.' },
  forbiddenWhat: 'the My calls page',
  previous: 'Previous page',
  next: 'Next page',
  firstPage: 'This is the first page',
  lastPage: 'This is the last page',
  range: (from: number, to: number, total: number) => `${String(from)} to ${String(to)} of ${String(total)}`,
} as const;
