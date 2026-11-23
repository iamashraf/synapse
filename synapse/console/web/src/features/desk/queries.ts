import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, request } from '@/api';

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

export const TRANSCRIPT_POLL_MS = 2500;

/** One call with its masked transcript. Live events patch this same cache entry (live/cache.ts); an agent gets no call events
 *  (call-state carries no owner on them), so it also re-reads until the call ends. */
export function useCallTranscript(id: string) {
  return useQuery({ ...apiQuery(endpoints.call, { params: { id } }),
    refetchInterval: (q) => (q.state.data?.state === 'ended' || q.state.errorUpdateCount >= 3 ? false : TRANSCRIPT_POLL_MS) });
}

/** Keeps the agent signed in to call-state while not Offline. A missed beat is retried by the next one. */
export function useHeartbeat(on: boolean, every = HEARTBEAT_MS): void {
  useEffect(() => {
    if (!on) return;
    const beat = () => { request(endpoints.agentHeartbeat).catch(() => undefined); };
    beat();
    const timer = setInterval(beat, every);
    return () => { clearInterval(timer); };
  }, [on, every]);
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
