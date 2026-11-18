import { setTransport, type Transport, type TransportRequest } from '@/api';
import { checkPassword, reasons } from './rules';

/** Obviously fake. Valid once, like a real invite. Never a real code. */
export const FIXTURE_INVITE = 'ABCD-2345-EFGH-JK67';
/** This username answers 429 so the rate-limited state can be shown. */
export const FIXTURE_RATE_LIMITED_USER = 'rate.limited';

const used = new Set<string>();
export const resetFixtureInvites = () => { used.clear(); };

const json = (status: number, code: string, details?: Record<string, unknown>) =>
  new Response(JSON.stringify({ error: { code, message: 'fixture', ref: 'e-7f31c2', ...(details && { details }) } }), {
    status,
    headers: { 'Content-Type': 'application/json', ...(status === 429 && { 'Retry-After': '60' }) },
  });

/** Answers POST /api/activate from fake rules and hands everything else to `base`. */
export function withActivateFixtures(base: Transport): Transport {
  return async (request: TransportRequest) => {
    if (request.method !== 'POST' || request.url !== '/api/activate') return base(request);
    if (request.scenario === 'error') return json(500, 'internal');
    if (request.scenario === 'forbidden') return json(403, 'forbidden');
    await new Promise((resolve) => setTimeout(resolve, request.scenario === 'slow' ? 1500 : 150));
    const body = JSON.parse(request.body ?? '{}') as { username?: string; invite_code?: string; new_password?: string };
    const name = body.username ?? '';
    if (name.trim().toLowerCase() === FIXTURE_RATE_LIMITED_USER) return json(429, 'rate_limited');
    const code = (body.invite_code ?? '').replace(/[^a-z0-9]/gi, '').toUpperCase();
    if (code !== FIXTURE_INVITE.replace(/-/g, '') || used.has(code)) return json(401, 'invalid_invite');
    const met = checkPassword(name, body.new_password ?? '');
    const weak = reasons.filter((reason) => !met[reason]);
    if (weak.length > 0) return json(400, 'weak_password', { reasons: weak });
    used.add(code);
    return new Response(null, { status: 204 });
  };
}

/** The base fixture transport is loaded on the first call, so a normal build never pulls it in. */
export function installActivateFixtures(): void {
  setTransport(withActivateFixtures(async (request) => (await import('@/api/fixtures/transport')).fixtureTransport(request)));
}
