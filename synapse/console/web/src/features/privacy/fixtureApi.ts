/**
 * In-browser fixtures for the privacy page: wire-shaped JSON, counts and a masked tail only. Scenario control for tests and dev tools.
 * Nothing here reaches a normal build (queries.ts is the only caller, behind the VITE_FIXTURES check).
 */
import { ApiError } from '@/api';
import { fixtureLatency } from '@/api/fixtures/control';
import { routeLayer } from '@/api/fixtures/layer';

type Scenario = 'ok' | 'partial' | 'error' | 'slow' | 'forbidden' | 'notWired';
export const fixtureControl: { scenario: Scenario } = { scenario: 'ok' };
export const resetPrivacyFixtures = (): void => { fixtureControl.scenario = 'ok'; };
let erased = 1;

async function serve(signal: AbortSignal, make: () => unknown): Promise<unknown> {
  await new Promise((resolve) => setTimeout(resolve, fixtureLatency(fixtureControl.scenario === 'slow')));
  signal.throwIfAborted();
  const { scenario } = fixtureControl;
  if (scenario === 'error') throw new ApiError('http', 'fixture error', 503, 'dependency_down', 'e-7f31c2');
  if (scenario === 'forbidden') throw new ApiError('http', 'fixture forbidden', 403, 'forbidden');
  if (scenario === 'notWired') throw new ApiError('http', 'fixture not wired', 503, 'not_configured');
  return JSON.parse(JSON.stringify(make())) as unknown;
}

export const privacyLayer = routeLayer([
  { method: 'GET', path: /^\/api\/admin\/erasure\/summary$/, make: (r) => serve(r.signal, () => ({ enrolled: 12, opted_out: 3, erased })) },
  { method: 'POST', path: /^\/api\/admin\/erasure$/, make: (r) => serve(r.signal, () => {
    const body = JSON.parse(r.body ?? '{}') as { customer_id?: string; confirm_customer_id?: string };
    if (body.customer_id === undefined || body.customer_id !== body.confirm_customer_id) throw new ApiError('http', 'bad shape', 422, 'invalid_request');
    const partial = fixtureControl.scenario === 'partial';
    if (!partial) erased += 1;
    return { done: !partial, remaining: partial ? ['voiceprint'] : [], customer: `C**${body.customer_id.slice(-2)}` };
  }) },
]);
