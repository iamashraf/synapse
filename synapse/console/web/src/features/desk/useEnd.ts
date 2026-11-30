import { useMutation } from '@tanstack/react-query';
import { endpoints, request, type HandBackBody } from '@/api';

/** Hands the call back to the AI with the closed summary. The outcome is saved with it, so no wrap-up follows. */
export function useEnd(eid: string) {
  return useMutation({ mutationFn: (body: HandBackBody) => request(endpoints.agentEnd, { params: { eid }, body }) });
}
