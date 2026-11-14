import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError, request } from '@/api';

/** No server push yet, so the open chat is polled. */
const POLL_MS = 3000;

/** The assistant answers 503 on every route while it is down. */
export const isDown = (error: unknown): boolean => isApiError(error) && error.status === 503;

const retryUnlessClient = (count: number, error: unknown) => count < 2 && !(isApiError(error) && (error.status ?? 0) < 500);

export const useAssistantStatus = () => useQuery(apiQuery(endpoints.assistantStatus));

export const useStartChat = () => useMutation({ mutationFn: () => request(endpoints.assistantSessionCreate) });

export function useEndChat(sid: string) {
  return useMutation({ mutationFn: () => request(endpoints.assistantSessionEnd, { params: { sid } }) });
}

export const useMessages = (sid: string) =>
  useQuery({ ...apiQuery(endpoints.assistantMessages, { params: { sid } }), refetchInterval: POLL_MS, retry: retryUnlessClient });

export const useProposals = (sid: string) =>
  useQuery({ ...apiQuery(endpoints.assistantProposals, { params: { sid } }), refetchInterval: POLL_MS, retry: retryUnlessClient });

export function useSend(sid: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (text: string) => request(endpoints.assistantMessagePost, { params: { sid }, body: { text } }),
    onSuccess: () => client.invalidateQueries({ queryKey: ['assistantMessages'] }),
  });
}

/** Accept stages a draft only. It never publishes. */
export function useAccept(sid: string, pid: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { readonly changeIds: readonly string[]; readonly baseRev: number | null }) =>
      request(endpoints.assistantAccept, { params: { sid, pid }, body: { change_ids: body.changeIds, if_match_rev: body.baseRev ?? 0 } }),
    onSettled: () => client.invalidateQueries({ queryKey: ['assistantProposals'] }),
  });
}

export function useReject(sid: string, pid: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => request(endpoints.assistantReject, { params: { sid, pid } }),
    onSettled: () => client.invalidateQueries({ queryKey: ['assistantProposals'] }),
  });
}
