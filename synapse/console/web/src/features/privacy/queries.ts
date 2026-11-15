import { useQuery } from '@tanstack/react-query';
import { apiQuery, arrayOf, bool, literal, num, object, str, type Endpoint } from '@/api';

const out = object({ done: bool, remaining: arrayOf(literal('memory', 'voiceprint')), customer: str });
const summary = object({ enrolled: num, opted_out: num, erased: num });
export type ErasureResult = ReturnType<typeof out>;

/** Defined here because src/api/endpoints.ts is shared. The customer id goes in the body only; the answer carries a masked tail. */
export const erasePost: Endpoint<'/api/admin/erasure', { readonly customer_id: string; readonly confirm: true }, ErasureResult> =
  { key: 'erasurePost', method: 'POST', path: '/api/admin/erasure', parse: out };
export const summaryGet: Endpoint<'/api/admin/erasure/summary', never, ReturnType<typeof summary>> =
  { key: 'erasureSummary', method: 'GET', path: '/api/admin/erasure/summary', parse: summary };

export const useSummary = () => useQuery(apiQuery(summaryGet));
