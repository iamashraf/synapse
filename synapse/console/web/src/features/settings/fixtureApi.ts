import { setTransport, type Transport, type TransportRequest } from '@/api';
import { checkPassword, reasons } from './rules';

/** Obviously fake. The only current password the fixture accepts. */
export const FIXTURE_CURRENT = 'current-placeholder-0000';

const json = (status: number, code: string, details?: Record<string, unknown>) =>
  new Response(JSON.stringify({ error: { code, message: 'fixture', ref: 'e-7f31c2', ...(details && { details }) } }), {
    status,
    headers: { 'Content-Type': 'application/json', ...(status === 429 && { 'Retry-After': '60' }) },
  });

/** Answers POST /api/me/password from fake rules and hands everything else to `base`. */
export function withPasswordFixtures(base: Transport): Transport {
  return async (request: TransportRequest) => {
    if (request.method !== 'POST' || request.url !== '/api/me/password') return base(request);
    if (request.scenario === 'error') return json(500, 'internal');
    if (request.scenario === 'forbidden') return json(403, 'forbidden');
    await new Promise((resolve) => setTimeout(resolve, request.scenario === 'slow' ? 1500 : 150));
    const body = JSON.parse(request.body ?? '{}') as { current?: string; new?: string };
    if (body.current !== FIXTURE_CURRENT) return json(401, 'invalid_credentials');
    // The fixture user's name is not known here, so the username rule is checked with an empty name.
    const met = checkPassword('', body.new ?? '', body.current);
    const weak = reasons.filter((reason) => !met[reason]);
    if (weak.length > 0) return json(400, 'weak_password', { reasons: weak });
    return new Response(null, { status: 204 });
  };
}

/** The base fixture transport is loaded on the first call, so a normal build never pulls it in. */
export function installPasswordFixtures(): void {
  setTransport(withRoutingFixtures(withPasswordFixtures(async (request) => (await import('@/api/fixtures/transport')).fixtureTransport(request))));
}

/** Fixture mode: the routing mode lives in this variable. The `error`, `forbidden` and `slow` scenarios apply to GET and PUT. */
export function withRoutingFixtures(base: Transport): Transport {
  let state = { mode: 0, version: 0, changed_by: null as string | null, changed_at: null as number | null };
  return async (request: TransportRequest) => {
    if (request.url !== '/api/routing/mode') return base(request);
    if (request.scenario === 'error') return json(500, 'internal');
    if (request.scenario === 'forbidden') return json(403, 'forbidden');
    if (request.method === 'PUT') {
      const { mode: sent, version } = JSON.parse(request.body ?? '{}') as { mode?: unknown; version?: unknown };
      if (sent !== 0 && sent !== 1 && sent !== 2 || typeof version !== 'number') return json(422, 'invalid');
      if (version !== state.version) return json(409, 'conflict');
      if (sent !== state.mode) state = { mode: sent, version: state.version + 1, changed_by: 'Fixture user', changed_at: Date.now() / 1000 };
    }
    await new Promise((resolve) => setTimeout(resolve, request.scenario === 'slow' ? 1500 : 100));
    return new Response(JSON.stringify(state), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
}
