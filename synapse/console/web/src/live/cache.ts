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

/** SSE ids already applied, per client: with an id, only the same id twice is a duplicate. */
const seenEventIds = new WeakMap<QueryClient, Set<string>>();
function firstTime(queryClient: QueryClient, eventId: string | undefined): boolean {
  if (eventId === undefined) return true;
  const seen = seenEventIds.get(queryClient) ?? new Set<string>();
  seenEventIds.set(queryClient, seen);
  if (seen.has(eventId)) return false;
  seen.add(eventId);
  return true;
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
      if (!firstTime(queryClient, event.eventId)) return;
      const byId = event.eventId !== undefined;
      updateCall(queryClient, event.id, undefined, (detail) => {
        const turn = { at: event.at, who: event.who, text: event.text };
        const known = !byId && detail.transcript.some((t) => t.at === turn.at && t.who === turn.who && t.text === turn.text);
        return known ? detail : { ...detail, transcript: [...detail.transcript, turn] };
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
