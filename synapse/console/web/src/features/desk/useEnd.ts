import { useMutation } from '@tanstack/react-query';
import { endpoints, request } from '@/api';

/** Hands the call back to the AI and moves this agent to wrap-up. */
export function useEnd(eid: string) {
  return useMutation({ mutationFn: () => request(endpoints.agentEnd, { params: { eid } }) });
}
