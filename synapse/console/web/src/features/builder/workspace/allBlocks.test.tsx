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

it('stops when the server repeats a cursor instead of paging forever', async () => {
  let calls = 0;
  setTransport(() => { calls += 1; return Promise.resolve(new Response(JSON.stringify({ items: [row], next: 'same' }), { status: 200, headers: { 'Content-Type': 'application/json' } })); });
  const client = testQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => useQuery(allBlocksQuery), { wrapper });
  await waitFor(() => { expect(result.current.isSuccess).toBe(true); });
  expect(calls).toBe(2);
  expect(result.current.data).toHaveLength(2);
});

it('useBlocks follows the cursor to the end and merges the pages', async () => {
  const pages: Record<string, { items: unknown[]; next: string | null }> = { '': { items: [row], next: 'c1' }, c1: { items: [{ ...row, name: 'two' }], next: null } };
  setTransport((req) => Promise.resolve(new Response(JSON.stringify(pages[new URL(req.url, 'http://x').searchParams.get('after') ?? '']), { status: 200, headers: { 'Content-Type': 'application/json' } })));
  const client = testQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => useBlocks('all'), { wrapper });
  await waitFor(() => { expect(result.current.data?.items).toHaveLength(2); });
  expect(result.current.data?.next).toBeNull();
});

it('useBlocks stops at a repeated cursor and keeps next set', async () => {
  let calls = 0;
  setTransport(() => { calls += 1; return Promise.resolve(new Response(JSON.stringify({ items: [row], next: 'same' }), { status: 200, headers: { 'Content-Type': 'application/json' } })); });
  const client = testQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => useBlocks('all'), { wrapper });
  await waitFor(() => { expect(result.current.data?.items).toHaveLength(2); });
  expect(calls).toBe(2);
  expect(result.current.data?.next).toBe('same');
});
