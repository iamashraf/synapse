import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError, request } from '@/api';

const POLL_MS = 3000;

/** The gateway answers 503 while the studio is down (dependency_down) or not wired (not_configured). */
export const isDown = (error: unknown): boolean => isApiError(error) && error.status === 503;
export const isUnconfigured = (error: unknown): boolean => isApiError(error) && error.code === 'not_configured';

export const retryUnlessClient = (count: number, error: unknown) => count < 2 && !(isApiError(error) && (error.status ?? 0) < 500);

export const useStartChat = () => useMutation({ mutationFn: () => request(endpoints.assistantSessionCreate) });

/** Best effort: a failed end still leaves, as the studio expires an idle chat after 8 hours. */
export const endChatQuietly = (id: string, keepalive = false) => { void request(endpoints.assistantSessionEnd, { params: { s: id }, keepalive }).catch(() => undefined); };
export const useEndChat = (sid: string) => useMutation({ mutationFn: () => request(endpoints.assistantSessionEnd, { params: { s: sid } }) });

export const useMessages = (sid: string) =>
  useQuery({ ...apiQuery(endpoints.assistantMessages, { params: { s: sid } }), refetchInterval: POLL_MS, retry: retryUnlessClient });

export const useProposals = (sid: string) =>
  useQuery({ ...apiQuery(endpoints.assistantProposals, { params: { s: sid } }), refetchInterval: POLL_MS, retry: retryUnlessClient });

export function useSend(sid: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (text: string) => request(endpoints.assistantMessagePost, { params: { s: sid }, body: { text } }),
    onSuccess: () => client.invalidateQueries({ queryKey: ['assistantMessages'] }),
  });
}

/** Voice mode saves each valid proposal, whole, through the same accept route as the button. It never publishes. */
export function useAutoSave(sid: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (p: { readonly id: string; readonly changeIds: readonly string[]; readonly baseRev: number | null }) =>
      request(endpoints.assistantAccept, { params: { s: sid, p: p.id }, body: { change_ids: p.changeIds, if_match_rev: p.baseRev ?? 0 } }),
    onSettled: () => Promise.all([client.invalidateQueries({ queryKey: ['assistantProposals'] }), client.invalidateQueries({ queryKey: ['assistantDraft'] })]),
  });
}

export const useDraft = (kind: string, name: string) =>
  useQuery({ ...apiQuery(endpoints.assistantDraft, { params: { kind, name } }), retry: retryUnlessClient });

/** Submit makes a candidate version only: the gate, test and going live stay with the person who publishes it. */
export function useSubmitDraft(kind: string, name: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (rev: number) => request(endpoints.assistantDraftSubmit, { params: { kind, name }, body: { expected_rev: rev } }),
    onSettled: () => client.invalidateQueries({ queryKey: ['assistantDraft'] }),
  });
}

/** Accept stages a draft only. It never publishes. */
export function useAccept(sid: string, pid: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { readonly changeIds: readonly string[]; readonly baseRev: number | null }) =>
      request(endpoints.assistantAccept, { params: { s: sid, p: pid }, body: { change_ids: body.changeIds, if_match_rev: body.baseRev ?? 0 } }),
    onSettled: () => Promise.all([client.invalidateQueries({ queryKey: ['assistantProposals'] }), client.invalidateQueries({ queryKey: ['assistantDraft'] })]),
  });
}
