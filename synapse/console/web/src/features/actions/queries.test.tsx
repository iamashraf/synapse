import { QueryClientProvider } from '@tanstack/react-query';
import { focusManager } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { testQueryClient } from '@/test/helpers';
import { useCallActions } from './queries';

afterEach(() => { setTransport(undefined); });

it('does not refetch an audited read when the window regains focus', async () => {
  const transport = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ call_id: 'c1', items: [], truncated: false }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
  setTransport(transport);
  const client = testQueryClient();
  const { result } = renderHook(() => useCallActions('c1', false), { wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider> });
  await waitFor(() => { expect(result.current.isSuccess).toBe(true); });
  act(() => { focusManager.setFocused(false); focusManager.setFocused(true); });
  await new Promise((done) => setTimeout(done, 50));
  expect(transport).toHaveBeenCalledTimes(1);
});
