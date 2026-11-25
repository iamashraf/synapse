/**
 * In-browser fixtures for the customer locks page: wire-shaped JSON, a masked tail only.
 * The typed id picks the case, so a test or a person at the dev server can reach every outcome:
 *   C4821 PIN locked, C4822 date of birth locked, C4823 both locked, C1234 known with both off, any other id (C7777) unknown: the same answer,
 *   C9001 the check is rate limited, C9002 the service is down, C9003 not configured, C9008 a slow check,
 *   then, all with both locks on: C9004 the unlock outcome is unknown, C9005 the lock was already lifted,
 *   C9006 the unlock is rate limited, C9007 the unlock fails because the service is down.
 * Nothing here reaches a normal build (queries.ts is the only caller, behind the VITE_FIXTURES check).
 */
import { fixtureLatency } from '@/api/fixtures/control';
import { pathOf } from '@/api/fixtures/layer';
import type { FixtureLayer } from '@/api/client';

const DOWN = { code: 'dependency_down', message: 'The lock service is not available right now. Nothing was confirmed.' };
const checkErrors: Record<string, readonly [number, { code: string; message: string }]> = {
  C9001: [429, { code: 'rate_limited', message: 'Too many lock checks. Try again in a minute.' }],
  C9002: [503, DOWN],
  C9003: [503, { code: 'not_configured', message: 'Customer locks are not configured on this server.' }],
};
const unlockErrors: Record<string, readonly [number, { code: string; message: string }]> = {
  C9004: [503, { code: 'outcome_unknown', message: 'The unlock result is not known. Check the lock status before trying again.' }],
  C9006: [429, { code: 'rate_limited', message: 'Too many unlocks. Try again in a minute.' }],
  C9007: [503, DOWN],
};
const start = (): Record<string, { pin: boolean; dob: boolean }> => ({
  C1234: { pin: false, dob: false }, C4821: { pin: true, dob: false }, C4822: { pin: false, dob: true }, C4823: { pin: true, dob: true },
  C9004: { pin: true, dob: true }, C9005: { pin: true, dob: true }, C9006: { pin: true, dob: true }, C9007: { pin: true, dob: true }, C9008: { pin: true, dob: true },
});
let state = start();
export const resetCustomerFixtures = (): void => { state = start(); };

const reply = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } });
const fail = ([status, error]: readonly [number, { code: string; message: string }]) =>
  reply(status, { error: { ...error, ref: 'e-7f31c2' } }, status === 429 ? { 'Retry-After': '60' } : {});

export const customersLayer: FixtureLayer = async (r) => {
  const path = pathOf(r);
  if (r.method !== 'POST' || (path !== '/api/customers/locks' && path !== '/api/customers/unlock')) return undefined;
  const body = JSON.parse(r.body ?? '{}') as { customer_id?: string; kind?: 'pin' | 'dob'; confirm?: boolean; confirm_customer_id?: string };
  const id = body.customer_id ?? '';
  if (!/^C[0-9]{4}$/.test(id)) return reply(422, { error: { code: 'invalid_request', message: 'The request is not valid.', ref: 'e-7f31c2' } });
  await new Promise((resolve) => setTimeout(resolve, fixtureLatency(id === 'C9008')));
  const tail = `C**${id.slice(-2)}`;
  const now = state[id] ?? { pin: false, dob: false };
  if (path === '/api/customers/locks') {
    const e = checkErrors[id];
    return e ? fail(e) : reply(200, { customer: tail, pin_locked: now.pin, dob_locked: now.dob });
  }
  if (body.confirm !== true || body.confirm_customer_id !== id || (body.kind !== 'pin' && body.kind !== 'dob')) return reply(422, { error: { code: 'invalid_request', message: 'The request is not valid.', ref: 'e-7f31c2' } });
  const e = unlockErrors[id];
  if (e) return fail(e);
  const was = now[body.kind];
  if (id !== 'C9005') state[id] = { ...now, [body.kind]: false }; // C9005 answers "was not locked" and keeps its state, as a race would
  return reply(200, { customer: tail, kind: body.kind, unlocked: id !== 'C9005' && was });
};
