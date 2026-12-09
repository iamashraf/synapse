import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints } from '@/api';

const WALL_EVERY_MS = 5000;

/**
 * Recent calls, live and ended. Live events write into this same cache entry (live/cache.ts); no event carries a call's
 * wall row (mood, watcher findings, interventions, score), so the list is also reread every 5 s.
 */
export function useWallCalls() {
  return useQuery({ ...apiQuery(endpoints.calls), refetchInterval: WALL_EVERY_MS });
}

/** One call with its transcript and path. Live call.step / call.transcript / call.ended events write into this entry. */
export function useCallDetail(id: string) {
  return useQuery(apiQuery(endpoints.call, { params: { id } }));
}
