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
  setTransport(withPasswordFixtures(async (request) => (await import('@/api/fixtures/transport')).fixtureTransport(request)));
}
