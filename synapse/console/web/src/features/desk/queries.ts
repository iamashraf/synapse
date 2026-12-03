import { useCallback, useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints, isApiError, request, type Heartbeat } from '@/api';

export const OFFER_POLL_MS = 3000;
/** call-state signs an agent out after 45 s without a heartbeat. */
export const HEARTBEAT_MS = 15_000;

/** The offers for this agent. Only polls while the agent is Ready and holds no call. */
export function useOffers(enabled: boolean) {
  return useQuery({ ...apiQuery(endpoints.agentOffers), enabled, refetchInterval: enabled ? OFFER_POLL_MS : false, staleTime: 0 });
}

export const ASIDE_POLL_MS = 4000;
/** A supervisor's whisper for this agent: a token while one is open, else null. Polled only while on a live voice call. */
export function useAside(enabled: boolean) {
  return useQuery({ ...apiQuery(endpoints.agentAside), enabled, refetchInterval: enabled ? ASIDE_POLL_MS : false, staleTime: 0 });
}

/** The queues this call can move to. Never cached past the dialog: whether a queue is open or staffed changes by the minute. */
export function useTransferTargets(eid: string) {
  return useQuery({ ...apiQuery(endpoints.agentTransferTargets, { params: { eid } }), staleTime: 0, gcTime: 0, retry: false });
}

/** Moves the call to the queue `qid`. The answer's eid is the NEW escalation in that queue, never this desk's own call.
 *  `onMoved` is an option of the mutation itself, so it runs even if the dialog that asked has gone. */
export function useTransfer(eid: string, onMoved: (name: string | null) => void, onSettled?: () => void) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (qid: string) => request(endpoints.agentTransfer, { params: { eid }, body: { qid } }),
    onSuccess: (out) => { onMoved(out.name); },
    // A queue that stopped taking calls is read again, so the list tells the truth. Other refusals leave the list as it is.
    onError: (error) => { if (isApiError(error) && (error.code === 'target_unavailable' || error.code === 'bad_target')) void client.invalidateQueries({ queryKey: apiQuery(endpoints.agentTransferTargets, { params: { eid } }).queryKey }); },
    onSettled: () => { onSettled?.(); },
  });
}

export const TRANSCRIPT_POLL_MS = 2500;

/** One call with its masked transcript. Live events patch this same cache entry (live/cache.ts); an agent gets no call events
 *  (call-state carries no owner on them), so while `poll` it also re-reads until the call ends. The desk turns `poll` off
 *  while the call's own live stream (/api/calls/{id}/live) carries the transcript, and back on when that stream is down. */
export function useCallTranscript(id: string, poll = true) {
  return useQuery({ ...apiQuery(endpoints.call, { params: { id } }),
    refetchInterval: (q) => (!poll || q.state.data?.state === 'ended' || q.state.errorUpdateCount >= 3 ? false : TRANSCRIPT_POLL_MS) });
}

/** This page's id, sent with each beat and with leaving, so call-state can ignore the late beats of a page that left.
 *  getRandomValues, not randomUUID: the console may be served without a secure context. */
const newPage = (): string => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('');
let page = newPage();
/** This tab, for its whole life: the close message it sends itself is not news. */
const TAB = newPage();
/** When one desk tab closes, the others beat at once, so the agent's mark ends before an offer is held back. */
const deskChannel = (): BroadcastChannel | undefined => (typeof BroadcastChannel === 'undefined' ? undefined : new BroadcastChannel('synapse-desk'));

const PRESENCE_KEY = ['desk', 'presence'] as const;
/** The last accepted heartbeat reply. `seq` is the number its beat was sent with. */
export interface ServerPresence extends Heartbeat { readonly seq: number }
let beats = 0;
/** The number the latest beat was sent with. The desk notes it at a click, so a reply to an earlier beat cannot undo the click. */
export const lastBeatSeq = (): number => beats;

/** The desk's own status change, noted as the server's latest word under the current beat number, so the shell knows at
 *  once (a reply to an older beat cannot undo it, and the desk does not apply it twice). */
export function useNotePresence(): (presence: Heartbeat['presence'], reason: string | null) => void {
  const client = useQueryClient();
  return (presence, reason) => { client.setQueryData<ServerPresence>(PRESENCE_KEY, { presence, reason, seq: beats }); };
}

/** What the server last said the agent's state is, from the heartbeat. */
export function useServerPresence(): ServerPresence | undefined {
  return useQuery<ServerPresence | null>({ queryKey: PRESENCE_KEY, queryFn: () => null, enabled: false, staleTime: Infinity }).data ?? undefined;
}

const PENDING_KEY = ['desk', 'pending-replies'] as const;
/** A reply the server took that the caller's transcript does not show yet. It is delivered once the transcript holds more
 *  than `after` person lines (lines land in the order typed). Memory only: never in browser storage. */
export interface PendingReply {
  readonly text: string;
  readonly after: number;
}
export function usePendingReplies(): readonly PendingReply[] {
  return useQuery<readonly PendingReply[]>({ queryKey: PENDING_KEY, queryFn: () => [], enabled: false, staleTime: Infinity }).data ?? [];
}
export function useSetPendingReplies(): (change: (pending: readonly PendingReply[]) => readonly PendingReply[]) => void {
  const client = useQueryClient();
  return useCallback((change) => { client.setQueryData<readonly PendingReply[]>(PENDING_KEY, (old) => change(old ?? [])); }, [client]);
}

const LIMITED_KEY = ['desk', 'beat-limited'] as const;
/** True while the latest beat was refused as rate limited (too many tabs): the desk says so instead of the agent being signed out without a word. */
export function useBeatLimited(): boolean {
  return useQuery<boolean>({ queryKey: LIMITED_KEY, queryFn: () => false, enabled: false, staleTime: Infinity }).data ?? false;
}

/** Keeps the agent signed in to call-state, and keeps each reply (the state the server holds) for the desk. A missed or unreadable beat is retried by the next one. */
export function useHeartbeat(on: boolean, every = HEARTBEAT_MS): void {
  const client = useQueryClient();
  useEffect(() => {
    if (!on) return;
    const beat = () => {
      const seq = ++beats;
      request(endpoints.agentHeartbeat, { body: { page } }).then((reply) => {
        client.setQueryData<ServerPresence>(PRESENCE_KEY, { ...reply, seq });
        client.setQueryData<boolean>(LIMITED_KEY, false);
      }).catch((error: unknown) => { if (isApiError(error) && error.status === 429) client.setQueryData<boolean>(LIMITED_KEY, true); });
    };
    beat();
    const timer = setInterval(beat, every);
    const channel = deskChannel();
    channel?.addEventListener('message', (event: MessageEvent) => { if ((event.data as { tab?: unknown } | null)?.tab !== TAB) beat(); });
    return () => { clearInterval(timer); channel?.close(); };
  }, [on, every, client]);
}

/** While `on`, tells the server when the page goes away (close, reload, navigate off), so a live chat goes back to the
 *  assistant after the grace unless the next page beats first. `fetch` with keepalive, not sendBeacon: it carries the CSRF header. */
export function useLeaving(on: boolean): void {
  useEffect(() => {
    if (!on) return;
    const leave = () => {
      request(endpoints.agentLeaving, { body: { page }, keepalive: true }).catch(() => undefined);
      page = newPage(); // a page kept for back/forward comes back as a new page: its beats must count
      const channel = deskChannel();
      channel?.postMessage({ tab: TAB });
      channel?.close();
    };
    window.addEventListener('pagehide', leave);
    return () => { window.removeEventListener('pagehide', leave); };
  }, [on]);
}

/** Epoch ms, refreshed every second, for the offer countdown. */
export function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => { setNow(Date.now()); }, 1000);
    return () => { clearInterval(timer); };
  }, []);
  return now;
}
