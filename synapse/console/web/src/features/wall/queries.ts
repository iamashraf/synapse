import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints } from '@/api';

/** The live calls list. Live events write into this same cache entry (live/cache.ts). */
export function useWallCalls() {
  return useQuery(apiQuery(endpoints.calls));
}
