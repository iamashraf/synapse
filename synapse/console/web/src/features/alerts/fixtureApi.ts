import { ApiError } from '@/api';
import { routeLayer } from '@/api/fixtures/layer';

export type AlertsScenario = 'ok' | 'empty' | 'error' | 'slow' | 'forbidden' | 'notWired';

/** Tests and dev tools pick the state here. */
export const fixtureControl: { scenario: AlertsScenario } = { scenario: 'ok' };

/** Wire-shaped (snake_case) and already masked by the "gateway". */
export const wireAlerts = {
  longWait: { id: 'a1', kind: 'long_wait', call_id: 'c1', caller_label: 'Caller ending 6042', line: 'Cards line', detail_code: 'waited_for_person', raised_at: '2026-11-14T10:02:00Z', waited_seconds: 108 },
  guardLock: { id: 'a2', kind: 'guard_lock', call_id: 'c2', caller_label: 'Caller ending 9150', line: 'Cards line', detail_code: 'injection_suspected', raised_at: '2026-11-14T10:03:10Z', waited_seconds: null },
  unknownKind: { id: 'a3', kind: 'fraud_hold', call_id: 'c3', caller_label: 'Caller ending 3317', line: 'Loans line', detail_code: 'something_new', raised_at: '2026-11-14T10:03:30Z', waited_seconds: null },
  service: { id: 'a4', kind: 'agent_unavailable', call_id: null, caller_label: null, line: null, detail_code: 'agent_not_joining', raised_at: '2026-11-14T10:04:00Z', waited_seconds: null },
} as const;

const initial = (): unknown[] => [wireAlerts.longWait, wireAlerts.guardLock];
let current: unknown[] = initial();

/** The server's list for the next poll. */
export function setFixtureAlerts(next: readonly unknown[]): void { current = [...next]; }
export function resetFixtureAlerts(): void { current = initial(); fixtureControl.scenario = 'ok'; }

const fail = (status: number, code: string, ref?: string) => new ApiError('http', `GET /api/alerts failed with ${String(status)}`, status, code, ref);

/** The wire JSON the gateway would send. queries.ts runs it through the real parser. */
export async function fixtureAlertsWire(): Promise<unknown> {
  const { scenario } = fixtureControl;
  if (scenario === 'slow') await new Promise((resolve) => setTimeout(resolve, 1500));
  if (scenario === 'forbidden') throw fail(403, 'forbidden');
  if (scenario === 'notWired') throw fail(404, 'not_found');
  if (scenario === 'error') throw fail(500, 'internal', 'e-7f31c2');
  return { alerts: scenario === 'empty' ? [] : current, truncated: false, server_time: new Date().toISOString() };
}

export const alertsLayer = routeLayer([{ method: 'GET', path: /^\/api\/alerts$/, make: fixtureAlertsWire }]);
