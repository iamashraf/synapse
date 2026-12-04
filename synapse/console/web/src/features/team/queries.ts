import { useQuery } from '@tanstack/react-query';
import { arrayOf, addFixtureLayer, isApiError, literal, nullable, num, object, request, str, type ApiError, type Endpoint, type Parser } from '@/api';

export const presences = ['ready', 'on_call', 'wrap_up', 'not_ready', 'offline'] as const;
export type Presence = (typeof presences)[number];

const rawMember = object({ id: str, name: str, presence: str, since: str, call_id: nullable(str) });
const queue = object({ id: str, name: str, waiting: num, oldest_wait_seconds: nullable(num), target_seconds: num });
const consults = object({ count: nullable(num), answer_rate: nullable(num), median_seconds: nullable(num) });
const window = object({
  service_level: nullable(num), asa_seconds: nullable(num), handle_seconds: nullable(num),
  escalation_rate: nullable(num), containment_rate: nullable(num), returned_to_ai: nullable(num),
  consults: nullable(consults),
});

export interface Member {
  readonly id: string;
  readonly name: string;
  readonly presence: Presence;
  readonly since: string;
  readonly callId: string | null;
}
export type MetricWindow = ReturnType<typeof window>;
export type TeamPresence = Readonly<{
  serverTime: string;
  members: Member[];
  /** Members left out for a presence this screen does not know. */
  dropped: number;
  queues: ReturnType<typeof queue>[];
  metrics: { hour: MetricWindow | null; today: MetricWindow | null };
}>;

const isPresence = literal(...presences);
const known = (value: string): value is Presence => presences.some((p) => p === value);

/** An unknown presence value drops that member only; a missing `metrics` rejects the whole payload. */
const parseTeamPresence: Parser<TeamPresence> = (value, path = '$') => {
  const body = object({
    server_time: str,
    members: arrayOf((v, p) => rawMember(v, p)),
    queues: arrayOf(queue),
    metrics: object({ hour: nullable(window), today: nullable(window) }),
  })(value, path);
  const members = body.members.flatMap((m) =>
    known(m.presence) ? [{ id: m.id, name: m.name, presence: isPresence(m.presence), since: m.since, callId: m.call_id }] : [],
  );
  return {
    serverTime: body.server_time,
    members,
    dropped: body.members.length - members.length,
    queues: body.queues,
    metrics: body.metrics,
  };
};

const teamPresence: Endpoint<'/api/team/presence', never, TeamPresence> = {
  key: 'teamPresence', method: 'GET', path: '/api/team/presence', parse: parseTeamPresence,
};

/** True for 404 (route missing) and 403: polling them again changes nothing. */
export const isSettled = (error: unknown): error is ApiError => isApiError(error) && (error.status === 404 || error.status === 403);

/** Tests shorten the poll here. */
export const pollControl = { ms: 10_000 };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).teamLayer(r));

export const teamKey = ['team-presence'] as const;

export function useTeam() {
  return useQuery({
    queryKey: teamKey,
    queryFn: ({ signal }) => request(teamPresence, { signal }),
    refetchInterval: (q) => (isSettled(q.state.error) ? false : pollControl.ms),
  });
}
