import { useQuery } from '@tanstack/react-query';
import { apiQuery, arrayOf, field, literal, nullable, num, object, optional, str, type Endpoint } from '@/api';

export const PAGE = 25;
export const OUTCOMES = ['success', 'refused', 'error', 'attempt'] as const;
export interface AuditFilter { readonly actor: string; readonly action: string; readonly resource: string; readonly outcome: string; readonly callId: string }
export const NO_FILTER: AuditFilter = { actor: '', action: '', resource: '', outcome: '', callId: '' };

// actor_name: a staff user's name for a console actor id (absent from an older server)
const row = object({ ts: nullable(str), actor: nullable(str), actorName: field('actor_name', optional(nullable(str))), action: nullable(str), resource: nullable(str), outcome: nullable(str), reason: nullable(str) });
export type AuditRow = ReturnType<typeof row>;
const page = object({ items: arrayOf(row), total: num, chain: literal('ok', 'off', 'broken', 'unreadable'), refusals: optional(literal('ok', 'off', 'unavailable')) });
const verified = object({ status: literal('verified', 'broken', 'not_configured', 'empty'), segments: num, rows: num, code: nullable(str) });
export type VerifyResult = ReturnType<typeof verified>;

/** Defined here because src/api/endpoints.ts is shared. The server caps the page size and the offset. */
export const verifyEndpoint: Endpoint<'/api/audit/verify', never, VerifyResult> = { key: 'auditVerify', method: 'GET', path: '/api/audit/verify', parse: verified };
const list = (filter: AuditFilter, offset: number): Endpoint<'/api/audit', never, ReturnType<typeof page>> => {
  const q = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
  for (const k of ['actor', 'action', 'resource', 'outcome'] as const) if (filter[k] !== '') q.set(k, filter[k]);
  if (filter.callId !== '') q.set('call_id', filter.callId.trim().toLowerCase());
  return { key: `audit-${q.toString()}`, method: 'GET', path: '/api/audit', parse: page, search: q.toString() };
};

export const useAudit = (filter: AuditFilter, offset: number) => useQuery(apiQuery(list(filter, offset)));
