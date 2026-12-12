import { MAX_BLOCK_PAGES, request, studioBlocks } from '@/api';

type Page = ReturnType<typeof studioBlocks.parse>;

const pageAt = (after: string | null) => ({ ...studioBlocks, search: `limit=100${after === null ? '' : `&after=${encodeURIComponent(after)}`}` });

/** Every studio block, following the cursor (a page holds at most 100). The key starts with "studio" so a refresh finds it;
 * it is not useBlocks('all')'s key, which caches one page, not an array. */
export const allBlocksQuery = {
  queryKey: ['studioBlocks', 'allPages'] as const,
  queryFn: async ({ signal }: { readonly signal: AbortSignal }): Promise<Page['items']> => {
    const items: Page['items'] = [];
    const seen = new Set<string>();
    for (let after: string | null = null, n = 0; n < MAX_BLOCK_PAGES; n += 1) {
      const page: Page = await request(pageAt(after), { signal });
      items.push(...page.items);
      // A cursor the server hands out twice would loop forever: stop there.
      if (page.next === null || seen.has(page.next)) return items;
      seen.add(page.next);
      after = page.next;
    }
    return items; // the page cap: a server that never ends its list cannot hold the builder
  },
};
