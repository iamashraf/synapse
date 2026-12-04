import { useMutation } from '@tanstack/react-query';
import { endpoints, request, type HandBackBody } from '@/api';

/** Hands the call back to the AI. No summary: this agent moves to wrap-up. With the closed summary: the outcome is saved with it, no wrap-up. */
export function useEnd(eid: string) {
  return useMutation({ mutationFn: (body?: HandBackBody) => request(endpoints.agentEnd, { params: { eid }, body }) });
}

/** Ends the call for the caller. Only the person holding the live call; this agent moves to wrap-up. */
export function useEndCall(eid: string) {
  return useMutation({ mutationFn: () => request(endpoints.agentEndCall, { params: { eid } }) });
}
