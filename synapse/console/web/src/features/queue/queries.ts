import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, arrayOf, literal, nullable, num, object, optional, request, str, type Endpoint } from '@/api';
// `field` is not in the api index; the validate helper is where the wire-key mapping lives.
import { field } from '@/api/validate';

const parseWaiting = object({
  id: str,
  callId: field('call_id', nullable(str)),
  callerLabel: field('caller_label', str),
  reason: str,
  queueName: field('queue_name', str),
  offeredTo: field('offered_to', nullable(str)),
  since: str,
});

const parseAgent = object({
  id: str,
  name: str,
  presence: literal('ready', 'on_call', 'wrap_up', 'not_ready', 'offline'),
  since: str,
  callId: field('call_id', nullable(str)),
});

/** `waitLimitSeconds` falls back to 180 in the screen when the gateway leaves it out. */
export const parseQueueOverview = object({
  waiting: arrayOf(parseWaiting),
  agents: arrayOf(parseAgent),
  waitLimitSeconds: field('wait_limit_seconds', optional(num)),
  serverTime: field('server_time', str),
});

export type QueueOverview = ReturnType<typeof parseQueueOverview>;
export type WaitingCaller = QueueOverview['waiting'][number];
export type QueueAgent = QueueOverview['agents'][number];

export const queueOverviewEndpoint: Endpoint<'/api/queue/overview', never, QueueOverview> = {
  key: 'queueOverview',
  method: 'GET',
  path: '/api/queue/overview',
  parse: parseQueueOverview,
};

export const DEFAULT_WAIT_LIMIT_SECONDS = 180;
export const POLL_MS = 5000;

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).queueLayer(r));

export function useQueueOverview() {
  return useQuery({
    queryKey: ['queueOverview'],
    queryFn: ({ signal }) =>
      // NOT WIRED YET: gateway route missing (GET /api/queue/overview). A 404 shows the "not connected" state.
      request(queueOverviewEndpoint, { signal }),
    refetchInterval: POLL_MS,
    retry: false, // the poll is the retry
  });
}
