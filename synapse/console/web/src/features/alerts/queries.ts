import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, arrayOf, ApiError, nullable, num, object, optional, request, str, type Endpoint, type Parser } from '@/api';

export const ALERTS_POLL_MS = 10_000;

// `field` is not exported from '@/api', so the wire (snake_case) shape is parsed, then renamed.
const parseWireAlert = object({
  id: str,
  /** Open set: "long_wait" and "guard_lock" are known, anything else renders as a generic warning. */
  kind: str,
  /** All three null: a service alert, a problem with the service itself rather than one call. */
  call_id: nullable(str),
  caller_label: nullable(str),
  line: nullable(str),
  detail_code: nullable(str),
  raised_at: str,
  waited_seconds: nullable(num),
  /** Only a target_missed alert: the agent version that misses a blocking target, and which measure. */
  agent: optional(str),
  version: optional(str),
  measure: optional(str),
  /** A nobody_ready or call_abandoned alert: the queue it is about. A limit alert: the agent and how many rows (loops, cost stops, over-limit results) are behind it. */
  queue: optional(str),
  count: optional(num),
});
const parseAlert = (value: unknown) => {
  const w = parseWireAlert(value);
  let call: { readonly id: string; readonly callerLabel: string; readonly line: string | null } | null = null;
  if (w.call_id !== null) {
    // The line is null for an alert read from the worker's audit trail, which knows the call but not its line.
    if (w.caller_label === null) throw new Error('a call alert needs its caller label');
    call = { id: w.call_id, callerLabel: w.caller_label, line: w.line };
  }
  const target = w.agent !== undefined && w.version !== undefined && w.measure !== undefined ? { agent: w.agent, version: w.version, measure: w.measure } : null;
  return { id: w.id, kind: w.kind, call, target, detailCode: w.detail_code, raisedAt: w.raised_at, waitedSeconds: w.waited_seconds, queue: w.queue ?? null, count: w.count ?? null, agent: w.agent ?? null };
};
export type Alert = ReturnType<typeof parseAlert>;

const parseEnvelope = object({ alerts: arrayOf((v) => v), truncated: nullable((v): boolean => v === true), server_time: str });

export const parseAlerts: Parser<{ readonly alerts: Alert[]; readonly dropped: number; readonly truncated: boolean; readonly serverTime: string }> = (value, path) => {
  const top = parseEnvelope(value, path);
  const alerts = top.alerts.flatMap((row) => {
    try { return [parseAlert(row)]; } catch { return []; }
  });
  return { alerts, dropped: top.alerts.length - alerts.length, truncated: top.truncated === true, serverTime: top.server_time };
};

const alertsEndpoint: Endpoint<'/api/alerts', never, ReturnType<typeof parseAlerts>> = { key: 'alerts', method: 'GET', path: '/api/alerts', parse: parseAlerts };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).alertsLayer(r));

export function useAlerts() {
  return useQuery({
    queryKey: ['alerts'],
    queryFn: ({ signal }) =>
      request(alertsEndpoint, { signal }),
    refetchInterval: ALERTS_POLL_MS,
    retry: false,
  });
}

export const isNotWired = (error: unknown): boolean => error instanceof ApiError && (error.status === 404 || error.code === 'not_found');
