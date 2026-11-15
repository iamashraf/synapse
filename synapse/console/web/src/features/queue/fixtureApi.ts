import { ApiError } from '@/api';
import { routeLayer } from '@/api/fixtures/layer';

export type QueueScenario = 'ok' | 'empty' | 'error' | 'slow' | 'forbidden' | 'notWired';

/** Tests and dev tools pick the state here. `payload` replaces the wire body of an ok answer. */
export const fixtureControl: { scenario: QueueScenario; payload: unknown } = { scenario: 'ok', payload: undefined };

export function resetQueueFixtures(): void {
  fixtureControl.scenario = 'ok';
  fixtureControl.payload = undefined;
}

/** Wire JSON, already masked by the gateway: labels carry the last four digits only. */
export const wireAgents = [
  { id: 'a_1', name: 'Sam Okafor', presence: 'on_call', since: '2026-11-14T09:10:31Z', call_id: 'c_77' },
  { id: 'a_2', name: 'Mira Chen', presence: 'ready', since: '2026-11-14T09:09:52Z', call_id: null },
  { id: 'a_3', name: 'Ines Duarte', presence: 'wrap_up', since: '2026-11-14T09:12:50Z', call_id: 'c_70' },
  { id: 'a_4', name: 'Tomas Berg', presence: 'not_ready', since: '2026-11-14T09:01:52Z', call_id: null },
  { id: 'a_5', name: '<img onerror=x>', presence: 'offline', since: '2026-11-14T07:13:52Z', call_id: null },
];

export const wireOverview = {
  waiting: [
    { id: 'w_1', call_id: 'c_91', caller_label: 'Caller ending 6042', reason: 'asked_for_person', queue_name: 'Cards', offered_to: null, since: '2026-11-14T09:12:04Z' },
    { id: 'w_2', call_id: 'c_92', caller_label: 'Caller ending 3319', reason: 'fee_check', queue_name: 'Cards', offered_to: null, since: '2026-11-14T09:13:18Z' },
  ],
  agents: wireAgents,
  wait_limit_seconds: 90,
  server_time: '2026-11-14T09:13:52Z',
};

const apiError = (status: number, code: string, ref?: string) => new ApiError('http', `queue fixture ${String(status)}`, status, code, ref);

/** The wire JSON the gateway would send. */
export async function fixtureWire(): Promise<unknown> {
  const { scenario, payload } = fixtureControl;
  if (scenario === 'slow') await new Promise((resolve) => setTimeout(resolve, 1500));
  if (scenario === 'forbidden') throw apiError(403, 'forbidden');
  if (scenario === 'notWired') throw apiError(404, 'not_found');
  if (scenario === 'error') throw apiError(503, 'dependency_down', 'q-7f3a21');
  if (payload !== undefined) return payload;
  return scenario === 'empty' ? { ...wireOverview, waiting: [] } : wireOverview;
}

export const queueLayer = routeLayer([{ method: 'GET', path: /^\/api\/queue\/overview$/, make: fixtureWire }]);
