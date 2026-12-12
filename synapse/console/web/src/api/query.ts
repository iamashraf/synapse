import { QueryClient, queryOptions, useQuery } from '@tanstack/react-query';
import { sendRequest, type LooseOptions, type RequestArgs } from './client';
import type { Endpoint } from './endpoints';
import { isApiError } from './errors';
import { studioBlocks } from './studio';

/**
 * Query options for a GET endpoint. Use it with `useQuery(apiQuery(endpoints.calls))`.
 * The key is the endpoint key plus its params, so live events can find and update it.
 * TanStack passes an abort signal, so a closed screen cancels its request.
 */
export function apiQuery<P extends string, B, R>(endpoint: Endpoint<P, B, R>, ...[options]: RequestArgs<P, B>) {
  const loose = options as unknown as LooseOptions | undefined;
  return queryOptions({
    queryKey: [endpoint.key, loose?.params ?? null, loose?.scenario ?? null] as const,
    queryFn: ({ signal }) => sendRequest(endpoint, { ...loose, signal }),
  });
}

/** One kind's studio objects, or 'all'. The kind goes to the server, which filters before it pages, and into the key, so each kind is its own query. */
export const useBlocks = (kind = 'all', enabled = true) => useQuery({
  enabled,
  queryKey: ['studioBlocks', kind] as const,
  queryFn: ({ signal }) => sendRequest(kind === 'all' ? studioBlocks : { ...studioBlocks, search: `${studioBlocks.search ?? ''}&kind=${encodeURIComponent(kind)}` }, { signal }),
});

const MAX_QUERY_RETRIES = 2;

/**
 * Only reads retry, and only on failures that can pass: a 4xx will not. Writes never retry,
 * so a POST cannot be sent twice.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 2000,
        retry: (failureCount, error) =>
          failureCount < MAX_QUERY_RETRIES && !(isApiError(error) && (error.status ?? 0) >= 400 && (error.status ?? 0) < 500),
      },
      mutations: { retry: false },
    },
  });
}
