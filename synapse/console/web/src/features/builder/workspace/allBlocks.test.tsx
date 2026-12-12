import { QueryClientProvider, useQuery } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, expect, it } from 'vitest';
import { setTransport, useBlocks } from '@/api';
import { testQueryClient } from '@/test/helpers';
import { allBlocksQuery } from './allBlocks';

afterEach(() => { setTransport(undefined); });

const row = { kind: 'flow', name: 'main', draft_rev: null, latest: null, test: null, live: null, gate: null };

it('keeps the every-page list and the one-page "all" list in separate cache entries', async () => {
  setTransport(() => Promise.resolve(new Response(JSON.stringify({ items: [row], next: null }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
  const client = testQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => ({ every: useQuery(allBlocksQuery), page: useBlocks('all') }), { wrapper });
  await waitFor(() => { expect(result.current.every.isSuccess && result.current.page.isSuccess).toBe(true); });
  expect(Array.isArray(result.current.every.data)).toBe(true);
  expect(result.current.page.data?.items).toHaveLength(1);
});
