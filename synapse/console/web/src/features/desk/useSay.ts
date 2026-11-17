import { useMutation } from '@tanstack/react-query';
import { endpoints, request } from '@/api';

/** Sends the person's typed turn. The text lives only in the component state and this request: no cache copy, no storage. */
export function useSay(eid: string) {
  return useMutation({
    mutationFn: (text: string) => request(endpoints.agentSay, { params: { eid }, body: { text } }),
    gcTime: 0,
  });
}
