import { useQuery } from '@tanstack/react-query';
import { LOUD_ALERT_KINDS } from '@/ui';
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
  /** The waiting call's queue's service-level target; null from an older server. */
  targetSeconds: field('target_seconds', optional(num)),
});

const parseAgent = object({
  id: str,
  name: str,
  presence: literal('ready', 'on_call', 'wrap_up', 'not_ready', 'offline'),
  since: str,
  callId: field('call_id', nullable(str)),
});

/** A caller who left while waiting for a person (last hour): the queue and the wait, no personal value. */
const parseAbandoned = object({
  id: str,
  callId: field('call_id', str),
  callerLabel: field('caller_label', str),
  queueName: field('queue_name', str),
  waitedSeconds: field('waited_seconds', num),
  at: str,
});

/** Today's calls that found no one: nobody signed in, or the queue was closed for the hours. */
const parseUnstaffed = object({ nobodySignedIn: field('nobody_signed_in', num), outsideHours: field('outside_hours', num) });

/** `waitLimitSeconds` falls back to 180 in the screen when the gateway leaves it out; a row's own `targetSeconds` wins over it. */
export const parseQueueOverview = object({
  waiting: arrayOf(parseWaiting),
  agents: arrayOf(parseAgent),
  waitLimitSeconds: field('wait_limit_seconds', optional(num)),
  serverTime: field('server_time', str),
  /** Both are missing from an older server. */
  abandoned: optional(arrayOf(parseAbandoned)),
  unstaffed: optional(parseUnstaffed),
});

export type QueueOverview = ReturnType<typeof parseQueueOverview>;
export type WaitingCaller = QueueOverview['waiting'][number];
export type QueueAgent = QueueOverview['agents'][number];
export type AbandonedCall = NonNullable<QueueOverview['abandoned']>[number];

/** Every read of the queue overview shares this key; a write that changes the queue invalidates it. */
export const queueOverviewKey = ['queueOverview'] as const;

const queueOverviewEndpoint: Endpoint<'/api/queue/overview', never, QueueOverview> = {
  key: queueOverviewKey[0],
  method: 'GET',
  path: '/api/queue/overview',
  parse: parseQueueOverview,
};

export const DEFAULT_WAIT_LIMIT_SECONDS = 180;
export const POLL_MS = 5000;

const parseAlertKinds = object({ alerts: arrayOf(object({ id: str, kind: str })) });
const alertKindsEndpoint: Endpoint<'/api/alerts', never, ReturnType<typeof parseAlertKinds>> = { key: 'queueAlertKinds', method: 'GET', path: '/api/alerts', parse: parseAlertKinds };
/** The alerts that call for a person's eyes. The sound plays for these only. */
/** Ids of the long_wait and queue_backlog alerts, polled while `on`. */
export function useLoudAlertIds(on: boolean) {
  return useQuery({ queryKey: ['queue', 'loudAlerts'], enabled: on, refetchInterval: 10_000, retry: false,
    queryFn: ({ signal }) => request(alertKindsEndpoint, { signal }).then((r) => r.alerts.filter((a) => LOUD_ALERT_KINDS.includes(a.kind)).map((a) => a.id)) });
}

if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).queueLayer(r));

export function useQueueOverview() {
  return useQuery({
    queryKey: queueOverviewKey,
    queryFn: ({ signal }) =>
      request(queueOverviewEndpoint, { signal }),
    refetchInterval: POLL_MS,
    retry: false,
  });
}
