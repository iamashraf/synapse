import { QueryClient, queryOptions, useInfiniteQuery } from '@tanstack/react-query';
import { useEffect } from 'react';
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

type Page = ReturnType<typeof studioBlocks.parse>;
export const MAX_BLOCK_PAGES = 50;

/** The page after `last`, or none: at the end, past the cap, or when the server hands out a cursor twice (it would loop forever). */
export const nextBlocksCursor = (last: Page, pages: readonly Page[]): string | undefined =>
  last.next === null || pages.length >= MAX_BLOCK_PAGES || pages.slice(0, -1).some((p) => p.next === last.next) ? undefined : last.next;

/**
 * One kind's studio objects, or 'all', every page: the server filters by kind before it pages, the cursor is followed
 * until it ends, and `data` is one merged list. If the cap stops it, `data.next` stays set so the screen can say there is more.
 */
export function useBlocks(kind = 'all', enabled = true) {
  const query = useInfiniteQuery({
    enabled,
    queryKey: ['studioBlocks', kind] as const,
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }): Promise<Page> => sendRequest({
      ...studioBlocks,
      search: `${studioBlocks.search ?? ''}${kind === 'all' ? '' : `&kind=${encodeURIComponent(kind)}`}${pageParam === null ? '' : `&after=${encodeURIComponent(pageParam)}`}`,
    }, { signal }),
    getNextPageParam: (last, pages) => nextBlocksCursor(last, pages),
    select: (data): Page => {
      const last = data.pages[data.pages.length - 1];
      return { items: data.pages.flatMap((p) => p.items), dropped: data.pages.reduce((n, p) => n + p.dropped, 0), next: last?.next ?? null };
    },
  });
  const { hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = query;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && !isFetchNextPageError) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage]);
  return query;
}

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
