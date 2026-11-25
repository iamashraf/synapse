import { useMutation } from '@tanstack/react-query';
import { addFixtureLayer, bool, literal, object, request, str, type Endpoint } from '@/api';

export type LockKind = 'pin' | 'dob';
const locks = object({ customer: str, pin_locked: bool, dob_locked: bool });
const unlock = object({ customer: str, kind: literal('pin', 'dob'), unlocked: bool });
export type LocksResult = ReturnType<typeof locks>;
export type UnlockResult = ReturnType<typeof unlock>;

/** Both are POSTs because the customer id must never sit in a URL. The answer carries a masked tail, never the id. */
export const locksPost: Endpoint<'/api/customers/locks', { readonly customer_id: string }, LocksResult> =
  { key: 'customerLocks', method: 'POST', path: '/api/customers/locks', parse: locks };
export const unlockPost: Endpoint<'/api/customers/unlock', { readonly customer_id: string; readonly kind: LockKind; readonly confirm: true; readonly confirm_customer_id: string }, UnlockResult> =
  { key: 'customerUnlock', method: 'POST', path: '/api/customers/unlock', parse: unlock };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).customersLayer(r));

/**
 * Mutations, not queries: nothing here is cached under a key, and the id is read from the caller's closure,
 * so it is never in the mutation's `variables` either.
 */
export const useCheckLocks = (id: () => string) =>
  useMutation({ mutationFn: () => request(locksPost, { body: { customer_id: id() } }) });
export const useUnlock = (id: () => string, again: () => string, kind: () => LockKind) =>
  useMutation({ mutationFn: () => request(unlockPost, { body: { customer_id: id(), kind: kind(), confirm: true, confirm_customer_id: again() } }) });
