import type { Presence } from './queries';

export const presenceOrder: readonly Presence[] = ['on_call', 'wrap_up', 'ready', 'not_ready', 'offline'];

export const presenceLabel: Readonly<Record<Presence, string>> = {
  ready: 'Ready',
  on_call: 'On call',
  wrap_up: 'Wrap-up',
  not_ready: 'Not ready',
  offline: 'Offline',
};

export const messages = {
  title: 'Team',
  none: '-',
  loading: 'Loading the team',
  updated: (time: string) => `Updated ${time} · Refreshes every 10 seconds`,
  lastFresh: (time: string) => `Last fresh ${time}`,
  stale: 'Stale',
  summaryLabel: 'Agents by state',
  summarySentence: (parts: readonly string[]) => parts.join(', '),
  agents: {
    title: 'Agents',
    hint: 'Arrow keys move between rows, Enter opens the call',
    table: 'Agents',
    columns: { name: 'Agent', state: 'State', since: 'Time in state', call: 'Call' },
    openCall: 'Open call',
    openCallFor: (name: string) => `Open call for ${name}`,
    empty: { title: 'No agents are signed in.', body: 'Calls go to the AI until someone sets Ready.' },
  },
  queues: {
    title: 'Queues',
    table: 'Queues',
    columns: { queue: 'Queue', waiting: 'Waiting', target: 'Target', oldest: 'Oldest wait' },
    target: (clock: string) => `Target ${clock}`,
    over: 'Over target',
    within: 'Within target',
    nobody: 'No one waiting',
    empty: { title: 'No queues are set up for your team.', body: 'Ask an admin to add a queue.' },
  },
  metrics: {
    title: 'Metrics',
    window: 'Metrics window',
    hour: 'Hour',
    today: 'Today',
    hourLabel: 'Last hour',
    todayLabel: 'Today',
    todayOnly: (value: string) => `Today only: ${value}`,
    todayOnlyNote: 'No hour value is defined',
    noData: (label: string) => `${label}, no data yet`,
    answered: (rate: string) => `Answered ${rate}`,
    median: (clock: string) => `median ${clock}`,
    labels: {
      service_level: 'Service level',
      asa_seconds: 'Average speed of answer',
      handle_seconds: 'Handle time',
      escalation_rate: 'Escalation rate',
      containment_rate: 'Containment rate',
      returned_to_ai: 'Returned to AI',
      consults: 'Consults',
    },
    reasons: {
      service_level: 'No calls offered yet',
      asa_seconds: 'No calls answered yet',
      handle_seconds: 'No calls handled yet',
      escalation_rate: 'No ended-call count yet',
      containment_rate: 'No ended-call count yet',
      returned_to_ai: 'No calls returned to the AI yet',
      consults: 'No consults yet',
    },
  },
  notWired: {
    title: 'The team view is not connected to the server yet.',
    body: 'Ask an admin to enable it, or try again later.',
  },
  forbidden: 'The team view needs the supervisor role. Ask an admin for the supervisor role.',
  error: { title: 'We could not load the team.', body: 'Check your connection, then try again.' },
  errorStale: (time: string) => `Showing data from ${time}.`,
} as const;
