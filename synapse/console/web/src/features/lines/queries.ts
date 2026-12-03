import { useQuery } from '@tanstack/react-query';
import { apiQuery, endpoints, type Scenario } from '@/api';

/** `scenario` only does anything in fixture mode. */
export function useLines(scenario?: Scenario) {
  return useQuery({
    ...apiQuery(endpoints.lines, scenario === undefined ? {} : { scenario }),
    ...(scenario === undefined ? {} : { retry: false }),
  });
}

export const useShadowedLines = () => useQuery(apiQuery(endpoints.shadowedLines));

/** The flows list: the versions a phone number can be bound to. */
export const useFlowVersions = () => useQuery(apiQuery(endpoints.flows));
