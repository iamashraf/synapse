import { ApiError } from '@/api';
import { routeLayer } from '@/api/fixtures/layer';

export type TeamScenario = 'ok' | 'empty' | 'error' | 'slow' | 'forbidden' | 'notWired';

/** Tests and dev tools choose the state here. `payload` replaces the ok body; `calls` counts requests. */
export const fixtureControl: { scenario: TeamScenario; payload: unknown; calls: number } = {
  scenario: 'ok', payload: undefined, calls: 0,
};

export function resetTeamFixture(): void {
  Object.assign(fixtureControl, { scenario: 'ok', payload: undefined, calls: 0 });
}

const ago = (now: number, seconds: number) => new Date(now - seconds * 1000).toISOString();
const member = (now: number, id: string, name: string, presence: string, seconds: number, call_id: string | null = null) =>
  ({ id, name, presence, since: ago(now, seconds), call_id });

/** Wire JSON (snake_case), already masked: staff names and ids only, no caller text. */
export function teamWire(now = Date.now()) {
  return {
    server_time: new Date(now).toISOString(),
    members: [
      member(now, 'u_sam', 'Sam', 'on_call', 252, 'c_8f2a'),
      member(now, 'u_lee', 'Lee', 'on_call', 90, 'c_91b0'),
      member(now, 'u_joy', 'Joy', 'on_call', 30, 'c_a3c4'),
      member(now, 'u_raj', 'Raj', 'wrap_up', 48),
      member(now, 'u_ana', 'Ana', 'ready', 65),
      member(now, 'u_kai', 'Kai', 'ready', 12),
      member(now, 'u_mo', 'Mo', 'not_ready', 570),
      member(now, 'u_o1', 'Ivy', 'offline', 7200),
      member(now, 'u_o2', 'Ned', 'offline', 7200),
      member(now, 'u_o3', 'Pia', 'offline', 7200),
      member(now, 'u_o4', 'Tom', 'offline', 7200),
    ],
    queues: [
      { id: 'general', name: 'General', waiting: 3, oldest_wait_seconds: 42, target_seconds: 30 },
      { id: 'cards', name: 'Cards', waiting: 1, oldest_wait_seconds: 12, target_seconds: 30 },
      { id: 'knowledge', name: 'Knowledge', waiting: 0, oldest_wait_seconds: null, target_seconds: 30 },
    ],
    metrics: {
      hour: { service_level: 0.86, asa_seconds: 19, handle_seconds: null, escalation_rate: null, containment_rate: null, returned_to_ai: null,
        consults: { count: null, answer_rate: null, median_seconds: null } },
      today: { service_level: 0.88, asa_seconds: 21, handle_seconds: 250, escalation_rate: 0.14, containment_rate: 0.86, returned_to_ai: 2,
        consults: { count: 5, answer_rate: 0.8, median_seconds: 22 } },
    },
  };
}

const apiError = (status: number, code: string, ref?: string) =>
  new ApiError('http', `GET /api/team/presence failed with ${String(status)}`, status, code, ref);

/** The wire JSON the gateway would send. */
export async function fixtureWire(): Promise<unknown> {
  fixtureControl.calls += 1;
  const { scenario } = fixtureControl;
  await new Promise((done) => setTimeout(done, scenario === 'slow' ? 1500 : 20));
  if (scenario === 'forbidden') throw apiError(403, 'forbidden');
  if (scenario === 'notWired') throw apiError(404, 'not_found');
  if (scenario === 'error') throw apiError(503, 'unavailable', 'e-7f31c2');
  if (scenario === 'empty') {
    const wire = teamWire();
    return { ...wire, members: [] };
  }
  return fixtureControl.payload ?? teamWire();
}

export const teamLayer = routeLayer([{ method: 'GET', path: /^\/api\/team\/presence$/, make: fixtureWire }]);
