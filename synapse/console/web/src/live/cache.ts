import type { QueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints } from '@/api';
import type { CallDetail, CallSummary } from '@/api';
import type { LiveEvent } from './events';

/**
 * Applies a change to one call in the list and, when it is cached, in its detail. `onItem` runs on
 * both (a detail is an item plus more); `onDetail` only on the detail. An unknown call changes nothing.
 */
function updateCall(
  queryClient: QueryClient,
  id: string,
  onItem?: <T extends CallSummary>(call: T) => T,
  onDetail?: (detail: CallDetail) => CallDetail,
): void {
  if (onItem) {
    queryClient.setQueryData(apiQuery(endpoints.calls).queryKey, (current) =>
      current ? { ...current, items: current.items.map((item) => (item.id === id ? onItem(item) : item)) } : current,
    );
  }
  queryClient.setQueryData(apiQuery(endpoints.call, { params: { id } }).queryKey, (current) => {
    if (!current) return current;
    const base = onItem ? onItem(current) : current;
    return onDetail ? onDetail(base) : base;
  });
}

/**
 * No event carries the verification tier, the handling agent or its step type, so after a step or the end, read the
 * detail and copy them into the list row. The live list is not refetched: it no longer holds an ended call.
 */
function refreshFromDetail(queryClient: QueryClient, id: string, endedAt?: string | null): void {
  void queryClient.query({ ...apiQuery(endpoints.call, { params: { id } }), staleTime: 0 })
    .then((detail) => {
      updateCall(queryClient, id, (call) => ({ ...call, tier: detail.tier, agent: detail.agent, stepType: detail.stepType, ...(endedAt !== undefined && { endedAt: call.endedAt ?? endedAt }) }));
    })
    .catch(() => undefined); // the cached values stay; the next reset rereads
}

const MAX_PENDING_CUTS = 50;
const MAX_SEEN_IDS = 5000;
/** True when the id was already applied; remembers it, forgetting the oldest past the cap. */
function seenBefore(seenIds: Set<string>, id: string): boolean {
  if (seenIds.has(id)) return true;
  seenIds.add(id);
  if (seenIds.size > MAX_SEEN_IDS) for (const oldest of seenIds) { seenIds.delete(oldest); break; }
  return false;
}
/** Per client: SSE ids already applied, the turn objects a live event put in the cache (the rest came from a fetch), and per call the cuts (speaker and seq) whose line has not arrived yet (capped). */
const transcriptState = new WeakMap<QueryClient, { seenIds: Set<string>; liveTurns: WeakSet<object>; pendingCuts: Map<string, string[]> }>();
function stateOf(queryClient: QueryClient) {
  const state = transcriptState.get(queryClient) ?? { seenIds: new Set<string>(), liveTurns: new WeakSet<object>(), pendingCuts: new Map<string, string[]>() };
  transcriptState.set(queryClient, state);
  return state;
}

/**
 * Live events write into the Query cache, so screens read queries only.
 * An event that carries its whole object updates the cache; one that does not invalidates.
 * New rows go on top; existing rows keep their place (the user may be reading one).
 */
export function applyLiveEvent(queryClient: QueryClient, event: LiveEvent): void {
  switch (event.type) {
    case 'call.started':
      queryClient.setQueryData(apiQuery(endpoints.calls).queryKey, (current) => {
        if (!current || current.items.some((item) => item.id === event.call.id)) return current;
        return { ...current, items: [event.call, ...current.items] };
      });
      return;
    case 'call.step': {
      const { step, at } = event;
      if (step === null || at === null) return; // a malformed step cannot move the call or join the path
      updateCall(queryClient, event.id, (call) => {
        // Events can arrive out of order: only a newer step moves the call, but every step joins the path.
        const newer = !(Date.parse(at) < Date.parse(call.stepEnteredAt ?? ''));
        return newer ? { ...call, step, stepEnteredAt: at } : call;
      }, (detail) => {
        const entry = { step, event: event.event, at };
        const known = detail.path.some((p) => p.step === entry.step && p.event === entry.event && p.at === entry.at);
        return known ? detail : { ...detail, path: [...detail.path, entry] };
      });
      refreshFromDetail(queryClient, event.id);
      return;
    }
    case 'call.transcript': {
      const { seenIds, liveTurns, pendingCuts } = stateOf(queryClient);
      const { eventId } = event;
      if (eventId !== undefined) {
        if (seenBefore(seenIds, eventId)) return;
      }
      updateCall(queryClient, event.id, undefined, (detail) => {
        const { seq, final, channel } = event;
        const turn = { at: event.at, who: event.who, text: event.text, ...(seq !== undefined && { seq }), ...(final !== undefined && { final }), ...(channel !== undefined && { channel }), ...(event.sources && { sources: event.sources }) };
        const same = (t: Pick<typeof turn, 'at' | 'who' | 'text'>) => t.at === turn.at && t.who === turn.who && t.text === turn.text;
        // No id: any identical line is a duplicate. With an id: only the fetched snapshot's copy is (then it counts as live).
        // A copy that already has a different seq is another line, not this one.
        const known = detail.transcript.find((t) => same(t) && (eventId === undefined || !liveTurns.has(t)) && (t.seq === undefined || seq === undefined || t.seq === seq));
        // An interim line (final === false) neither takes nor consumes a pending cut: the cut belongs to the final line.
        const waiting = pendingCuts.get(event.id) ?? [];
        const cutKey = seq === undefined ? undefined : `${String(event.who)}:${String(seq)}`;
        const pendingCut = cutKey !== undefined && final !== false && waiting.includes(cutKey);
        const cut = pendingCut || (event.truncated === true && final !== false); // a new line carries its own cut
        if (pendingCut) {
          const rest = waiting.filter((n) => n !== cutKey);
          if (rest.length > 0) pendingCuts.set(event.id, rest);
          else pendingCuts.delete(event.id);
        }
        if (known) {
          // The fetched copy has no seq: give it the live one (and the cut) so a later cut can match it.
          const marked = { ...known, ...(known.seq === undefined && seq !== undefined && { seq }), ...(cut && { truncated: true }) };
          if (marked.seq === known.seq && marked.truncated === known.truncated) {
            liveTurns.add(known);
            return detail;
          }
          liveTurns.add(marked);
          return { ...detail, transcript: detail.transcript.map((t) => (t === known ? marked : t)) };
        }
        const added = cut ? { ...turn, truncated: true } : turn;
        liveTurns.add(added);
        return { ...detail, transcript: [...detail.transcript, added] };
      });
      return;
    }
    case 'call.transcript_cut': {
      const { seenIds, liveTurns, pendingCuts } = stateOf(queryClient);
      if (event.eventId !== undefined) {
        if (seenBefore(seenIds, event.eventId)) return;
      }
      updateCall(queryClient, event.id, undefined, (detail) => {
        // Interim and final lines can share a seq: the cut marks the last final one, never an interim.
        const lines = detail.transcript.filter((t) => t.seq === event.seq && t.who === event.who && t.final !== false);
        const line = lines.findLast((t) => t.final === true) ?? lines.at(-1);
        const index = line === undefined ? -1 : detail.transcript.indexOf(line);
        if (line === undefined) {
          // The cut came before its line: remember the speaker and seq (bounded) and mark the line when it arrives.
          const waiting = pendingCuts.get(event.id) ?? [];
          const key = `${event.who}:${String(event.seq)}`;
          if (!waiting.includes(key)) pendingCuts.set(event.id, [...waiting, key].slice(-MAX_PENDING_CUTS));
          return detail;
        }
        if (line.truncated === true) return detail;
        const cut = { ...line, truncated: true };
        if (liveTurns.has(line)) liveTurns.add(cut);
        return { ...detail, transcript: detail.transcript.map((t, i) => (i === index ? cut : t)) };
      });
      return;
    }
    case 'call.ended':
      stateOf(queryClient).pendingCuts.delete(event.id);
      // An end time, once known, is kept: the event fills a missing one and never replaces it (a reason already known stays too).
      updateCall(queryClient, event.id, (call) => ({ ...call, state: 'ended', endedReason: call.state === 'ended' && call.endedReason !== null ? call.endedReason : event.reason, endedAt: call.endedAt ?? event.at }));
      refreshFromDetail(queryClient, event.id, event.at); // a reread without ended_at keeps the event's
      return;
    case 'flow.published':
      void queryClient.invalidateQueries({ queryKey: [endpoints.flows.key] });
      return;
    case 'line.bound':
      void queryClient.invalidateQueries({ queryKey: [endpoints.shadowedLines.key] });
      void queryClient.invalidateQueries({ queryKey: [endpoints.lines.key] });
      return;
    case 'reset':
      stateOf(queryClient).pendingCuts.clear();
      // studio reads are not live data, and the impact read writes an audit row: a reset reads neither again
      void queryClient.invalidateQueries({ predicate: (query) => !String(query.queryKey[0]).startsWith('studio') });
      return;
    case 'offer':
    case 'banner':
    case 'queue.counts':
    case 'presence':
      // Not cached: screens that care subscribe with useLiveEvents.
      return;
  }
}
