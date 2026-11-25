import { useMutation } from '@tanstack/react-query';
import { endpoints, request } from '@/api';

/** Sends the person's typed turn. The text lives in the component state, this request and, until the caller's transcript shows it, the in-memory pending list (queries.ts); never in browser storage. */
export function useSay(eid: string) {
  return useMutation({
    mutationFn: (text: string) => request(endpoints.agentSay, { params: { eid }, body: { text } }),
    gcTime: 0,
  });
}
