import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, arrayOf, nullable, num, object, request, str, type Endpoint } from '@/api';
import { routeLayer } from '@/api/fixtures/layer';

// The Floor reads the Team and Alerts endpoints with its own small parsers: features never import each other.
const window = object({ service_level: nullable(num), containment_rate: nullable(num), escalation_rate: nullable(num) });
const parseTeam = object({
  members: arrayOf(object({ id: str, presence: str })),
  queues: arrayOf(object({ id: str, name: str, waiting: num, oldest_wait_seconds: nullable(num), target_seconds: num })),
  metrics: object({ hour: nullable(window), today: nullable(window) }),
});
// call_id, caller_label and line are all null on a service alert (a problem with the service, not one call)
const parseAlerts = object({ alerts: arrayOf(object({ id: str, kind: str, call_id: nullable(str), caller_label: nullable(str), line: nullable(str) })) });
export type FloorTeam = ReturnType<typeof parseTeam>;
export type FloorWindow = ReturnType<typeof window>;

const teamEndpoint: Endpoint<'/api/team/presence', never, FloorTeam> = { key: 'floorTeam', method: 'GET', path: '/api/team/presence', parse: parseTeam };
const alertsEndpoint: Endpoint<'/api/alerts', never, ReturnType<typeof parseAlerts>> = { key: 'floorAlerts', method: 'GET', path: '/api/alerts', parse: parseAlerts };

const POLL_MS = 10_000;
export const useFloorTeam = () => useQuery({ queryKey: ['floor', 'team'], queryFn: ({ signal }) => request(teamEndpoint, { signal }), refetchInterval: POLL_MS, retry: false });
export const useFloorAlerts = () => useQuery({ queryKey: ['floor', 'alerts'], queryFn: ({ signal }) => request(alertsEndpoint, { signal }), refetchInterval: POLL_MS, retry: false });

// The check is spelled out so a normal build drops the fixture (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') {
  const w = { service_level: 0.88, containment_rate: 0.86, escalation_rate: 0.14 };
  const presences = ['on_call', 'on_call', 'wrap_up', 'ready', 'ready', 'not_ready', 'offline'];
  addFixtureLayer(routeLayer([
    {
      method: 'GET', path: /^\/api\/team\/presence$/,
      make: () => ({
        members: presences.map((presence, i) => ({ id: `u${String(i)}`, presence })),
        queues: [{ id: 'general', name: 'General', waiting: 3, oldest_wait_seconds: 42, target_seconds: 30 }, { id: 'cards', name: 'Cards', waiting: 0, oldest_wait_seconds: null, target_seconds: 30 }],
        metrics: { hour: { ...w, service_level: 0.86 }, today: w },
      }),
    },
    {
      method: 'GET', path: /^\/api\/alerts$/,
      make: () => ({ alerts: [{ id: 'a4', kind: 'agent_unavailable', call_id: null, caller_label: null, line: null }, { id: 'a2', kind: 'guard_lock', call_id: 'c2', caller_label: 'Caller ending 9150', line: 'Cards line' }, { id: 'a1', kind: 'long_wait', call_id: 'c1', caller_label: 'Caller ending 6042', line: 'Cards line' }] }),
    },
  ]));
}
