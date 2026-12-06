import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, type Scenario } from '@/api';

/** A request that never finishes should stay "loading" for the whole demo, not time out after 10 s. */
const HANG_TIMEOUT_MS = 24 * 60 * 60 * 1000;

/** `scenario` only does anything in fixture mode. */
export function useRecentCalls(scenario?: Scenario) {
  return useQuery({
    ...apiQuery(endpoints.calls, {
      ...(scenario === undefined ? {} : { scenario }),
      ...(scenario === 'hang' ? { timeoutMs: HANG_TIMEOUT_MS } : {}),
    }),
    ...(scenario === undefined ? {} : { retry: false }),
  });
}
