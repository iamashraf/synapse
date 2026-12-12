import { endpoints, request } from '@/api';

type Page = ReturnType<typeof endpoints.studioBlocks.parse>;

const pageAt = (after: string | null) => ({ ...endpoints.studioBlocks, search: `limit=100${after === null ? '' : `&after=${encodeURIComponent(after)}`}` });

/** Every studio block, following the cursor (a page holds at most 100). The key starts with "studio" so a refresh finds it;
 * it is not useBlocks('all')'s key, which caches one page, not an array. */
export const allBlocksQuery = {
  queryKey: ['studioBlocks', 'allPages'] as const,
  queryFn: async ({ signal }: { readonly signal: AbortSignal }): Promise<Page['items']> => {
    const items: Page['items'] = [];
    for (let after: string | null = null; ;) {
      const page: Page = await request(pageAt(after), { signal });
      items.push(...page.items);
      if (page.next === null) return items;
      after = page.next;
    }
  },
};
