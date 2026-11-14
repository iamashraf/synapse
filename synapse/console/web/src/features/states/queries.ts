import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, type Scenario } from '@/api';

/** A request that never finishes should stay "loading" for the whole demo, not time out after 10 s. */
const HANG_TIMEOUT_MS = 24 * 60 * 60 * 1000;

/**
 * Pattern: a feature's queries live in queries.ts. A screen never calls request() directly.
 * `scenario` only does anything in fixture mode; it lets this reference screen show every state.
 */
export function useRecentCalls(scenario?: Scenario) {
  return useQuery({
    ...apiQuery(endpoints.calls, {
      ...(scenario === undefined ? {} : { scenario }),
      ...(scenario === 'hang' ? { timeoutMs: HANG_TIMEOUT_MS } : {}),
    }),
    // The demo wants the error at once, not after two retries.
    ...(scenario === undefined ? {} : { retry: false }),
  });
}
