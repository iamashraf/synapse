import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, type Scenario } from '@/api';

/** `scenario` only does anything in fixture mode. */
export function useFlows(scenario?: Scenario) {
  return useQuery({
    ...apiQuery(endpoints.flows, scenario === undefined ? {} : { scenario }),
    ...(scenario === undefined ? {} : { retry: false }),
  });
}

export function useCatalogue() {
  return useQuery(apiQuery(endpoints.catalogue));
}

/** Two versions of one flow (a version's body never changes, so it is never stale), for a comparison. Both reads are shared with the editor's own, so no extra request when one is open. */
export function useVersionPair(flow: string, from: string, to: string, enabled = true) {
  const read = (version: string) => ({ ...apiQuery(endpoints.flowVersion, { params: { name: flow, version } }), enabled: enabled && version !== '', staleTime: Infinity });
  return { from: useQuery(read(from)), to: useQuery(read(to)) };
}
