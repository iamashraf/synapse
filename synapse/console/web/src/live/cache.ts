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

/** Per client: SSE ids already applied, and the turn objects a live event put in the cache (the rest came from a fetch). */
const transcriptState = new WeakMap<QueryClient, { seenIds: Set<string>; liveTurns: WeakSet<object> }>();
function stateOf(queryClient: QueryClient) {
  const state = transcriptState.get(queryClient) ?? { seenIds: new Set<string>(), liveTurns: new WeakSet<object>() };
  transcriptState.set(queryClient, state);
  return state;
}

/**
 * Live events write into the Query cache (spec 6.3), so screens read queries only.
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
      return;
    }
    case 'call.transcript': {
      const { seenIds, liveTurns } = stateOf(queryClient);
      const { eventId } = event;
      if (eventId !== undefined) {
        if (seenIds.has(eventId)) return;
        seenIds.add(eventId);
      }
      updateCall(queryClient, event.id, undefined, (detail) => {
        const turn = { at: event.at, who: event.who, text: event.text };
        const same = (t: typeof turn) => t.at === turn.at && t.who === turn.who && t.text === turn.text;
        // No id: any identical line is a duplicate. With an id: only the fetched snapshot's copy is (then it counts as live).
        const known = detail.transcript.find((t) => same(t) && (eventId === undefined || !liveTurns.has(t)));
        if (known) {
          liveTurns.add(known);
          return detail;
        }
        liveTurns.add(turn);
        return { ...detail, transcript: [...detail.transcript, turn] };
      });
      return;
    }
    case 'call.transcript_cut': {
      const { seenIds, liveTurns } = stateOf(queryClient);
      if (event.eventId !== undefined) {
        if (seenIds.has(event.eventId)) return;
        seenIds.add(event.eventId);
      }
      updateCall(queryClient, event.id, undefined, (detail) => {
        const index = detail.transcript.map((t) => t.who).lastIndexOf(event.who);
        const last = detail.transcript[index];
        // The event has no line key (contract v1.6c: seq is internal), so: only an unmarked last line of that speaker, and never one stamped after the cut.
        if (last === undefined || last.truncated === true) return detail;
        if (event.at !== null && last.at !== null && Date.parse(last.at) > Date.parse(event.at)) return detail;
        const cut = { ...last, truncated: true };
        if (liveTurns.has(last)) liveTurns.add(cut);
        return { ...detail, transcript: detail.transcript.map((t, i) => (i === index ? cut : t)) };
      });
      return;
    }
    case 'call.ended':
      updateCall(queryClient, event.id, (call) => (call.state === 'ended' && call.endedReason !== null ? call : { ...call, state: 'ended', endedReason: event.reason }));
      return;
    case 'flow.published':
      void queryClient.invalidateQueries({ queryKey: [endpoints.flows.key] });
      return;
    case 'line.bound':
      void queryClient.invalidateQueries({ queryKey: [endpoints.lines.key] });
      return;
    case 'queue.counts':
      queryClient.setQueryData(apiQuery(endpoints.queue).queryKey, (current) =>
        current
          ? {
              queues: current.queues.map((queue) =>
                queue.id === event.queue ? { ...queue, waiting: event.waiting } : queue,
              ),
            }
          : current,
      );
      return;
    case 'presence':
      queryClient.setQueryData(apiQuery(endpoints.team).queryKey, (current) =>
        current
          ? {
              members: current.members.map((member) =>
                member.id === event.userId ? { ...member, presence: event.presence } : member,
              ),
            }
          : current,
      );
      return;
    case 'reset':
      void queryClient.invalidateQueries();
      return;
    case 'offer':
    case 'banner':
      // Not cached: screens that care subscribe with useLiveEvents.
      return;
  }
}
