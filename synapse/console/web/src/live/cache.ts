import type { QueryClient } from '@tanstack/react-query';
import { apiQuery, endpoints } from '@/api';
import type { LiveEvent } from './events';

/**
 * Live events write into the Query cache (spec 6.3), so screens read queries only.
 * An event that carries its whole object updates the cache; one that does not invalidates.
 * New rows go on top; existing rows keep their place (the user may be reading one).
 */
export function applyLiveEvent(queryClient: QueryClient, event: LiveEvent): void {
  switch (event.type) {
    case 'call.upsert':
      queryClient.setQueryData(apiQuery(endpoints.calls).queryKey, (current) => {
        if (!current) return current;
        const known = current.items.some((item) => item.id === event.call.id);
        const items = known
          ? current.items.map((item) => (item.id === event.call.id ? event.call : item))
          : [event.call, ...current.items];
        return { ...current, items };
      });
      return;
    case 'call.ended':
      queryClient.setQueryData(apiQuery(endpoints.calls).queryKey, (current) =>
        current ? { ...current, items: current.items.filter((item) => item.id !== event.callId) } : current,
      );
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
