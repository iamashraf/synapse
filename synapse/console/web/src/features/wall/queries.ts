import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints } from '@/api';
import { lineLabel } from './names';

/** The live calls list. Live events write into this same cache entry (live/cache.ts). */
export function useWallCalls() {
  return useQuery(apiQuery(endpoints.calls));
}

/** One call with its transcript and path. Live call.step / call.transcript / call.ended events write into this entry. */
export function useCallDetail(id: string) {
  return useQuery(apiQuery(endpoints.call, { params: { id } }));
}

/** Line labels, so the wall and the detail never show a raw line id. */
export function useLineLabels() {
  const lines = useQuery(apiQuery(endpoints.lines)).data?.items;
  return (id: string) => lineLabel(lines, id);
}
