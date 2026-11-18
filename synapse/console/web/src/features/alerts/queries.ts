import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, arrayOf, ApiError, nullable, num, object, request, str, type Endpoint, type Parser } from '@/api';

export const ALERTS_POLL_MS = 10_000;

// `field` is not exported from '@/api', so the wire (snake_case) shape is parsed, then renamed.
const parseWireAlert = object({
  id: str,
  /** Open set: "long_wait" and "guard_lock" are known, anything else renders as a generic warning. */
  kind: str,
  call_id: str,
  caller_label: str,
  line: str,
  detail_code: nullable(str),
  raised_at: str,
  waited_seconds: nullable(num),
});
const parseAlert = (value: unknown) => {
  const w = parseWireAlert(value);
  return { id: w.id, kind: w.kind, callId: w.call_id, callerLabel: w.caller_label, line: w.line, detailCode: w.detail_code, raisedAt: w.raised_at, waitedSeconds: w.waited_seconds };
};
export type Alert = ReturnType<typeof parseAlert>;

const parseEnvelope = object({ alerts: arrayOf((v) => v), truncated: nullable((v): boolean => v === true), server_time: str });

/** A bad row is dropped, not the whole list; unknown fields are ignored. */
export const parseAlerts: Parser<{ readonly alerts: Alert[]; readonly truncated: boolean; readonly serverTime: string }> = (value, path) => {
  const top = parseEnvelope(value, path);
  const alerts = top.alerts.flatMap((row) => {
    try { return [parseAlert(row)]; } catch { return []; }
  });
  return { alerts, truncated: top.truncated === true, serverTime: top.server_time };
};

const alertsEndpoint: Endpoint<'/api/alerts', never, ReturnType<typeof parseAlerts>> = { key: 'alerts', method: 'GET', path: '/api/alerts', parse: parseAlerts };

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).alertsLayer(r));

export function useAlerts() {
  return useQuery({
    queryKey: ['alerts'],
    queryFn: ({ signal }) =>
      // NOT WIRED YET: gateway route missing. A 404 renders the "not connected" state.
      request(alertsEndpoint, { signal }),
    refetchInterval: ALERTS_POLL_MS,
    retry: false,
  });
}

export const isNotWired = (error: unknown): boolean => error instanceof ApiError && (error.status === 404 || error.code === 'not_found');
