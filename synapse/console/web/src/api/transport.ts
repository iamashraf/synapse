import type { Method } from './endpoints';

/**
 * Lets a screen ask the fixture API for a state: a slow answer, an empty list, an error, a 403.
 * The real transport ignores it, so it never reaches the gateway.
 */
export type Scenario = 'slow' | 'hang' | 'empty' | 'error' | 'forbidden' | 'unavailable' | 'flows_busy' | 'expired' | 'lost_race' | 'session_expired' | 'down'
  | 'refusals_unavailable' | 'refusals_off'
  | 'transfer_conflict' | 'transfer_bad_target' | 'transfer_target_unavailable' | 'transfer_limit' | 'transfer_rate_limited' | 'transfer_unknown'
  | 'take_over_refused' | 'take_over_busy';

export interface TransportRequest {
  readonly method: Method;
  readonly url: string;
  readonly headers: Readonly<Record<string, string>>;
  readonly body: string | undefined;
  readonly signal: AbortSignal;
  readonly scenario: Scenario | undefined;
  readonly keepalive?: boolean | undefined;
}

/** Anything that turns a request into a Response: `fetch` in production, the fixture adapter in fixture mode. */
export type Transport = (request: TransportRequest) => Promise<Response>;

export const fetchTransport: Transport = ({ method, url, headers, body, signal, keepalive }) =>
  fetch(url, {
    method,
    headers,
    body: body ?? null,
    signal,
    keepalive: keepalive ?? false,
    credentials: 'same-origin',
    cache: 'no-store',
    redirect: 'error',
  });
