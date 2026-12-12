import { QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { LiveContext, type EventSourceLike } from '@/live/LiveProvider';
import { testQueryClient } from '@/test/helpers';
import { useChat } from './queries';

type Listener = (event: MessageEvent<string>) => void;
class FakeSource implements EventSourceLike {
  readonly listeners = new Map<string, Listener[]>();
  constructor(readonly url: string) {}
  addEventListener(type: string, listener: Listener): void { this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]); }
  close(): void { return undefined; }
  emit(type: string, data = '{}'): void {
    const event = new MessageEvent<string>(type, { data });
    act(() => { this.listeners.get(type)?.forEach((listener) => { listener(event); }); });
  }
}

let client = testQueryClient();
let sources: FakeSource[];
let seen: string[];
const messages = () => seen.filter((u) => u.endsWith('/messages?limit=100')).length;
const proposals = () => seen.filter((u) => u.endsWith('/proposals')).length;
const wrapper = ({ children }: { readonly children: ReactNode }) => (
  <QueryClientProvider client={client}>
    <LiveContext value={{ state: { status: 'open', attempt: 0, lastFreshAt: undefined }, subscribe: () => () => undefined, retry: () => undefined, createSource: (url) => { const s = new FakeSource(url); sources.push(s); return s; } }}>{children}</LiveContext>
  </QueryClientProvider>
);
const last = () => (sources.at(-1) ?? new FakeSource(''));
const tick = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };

beforeEach(() => {
  vi.useFakeTimers();
  client = testQueryClient();
  sources = [];
  seen = [];
  setTransport((request) => {
    seen.push(new URL(request.url, 'https://console.localhost').pathname + new URL(request.url, 'https://console.localhost').search);
    const body = request.url.includes('/proposals') ? { items: [] } : { items: [], next: null };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }));
  });
});
afterEach(() => { vi.useRealTimers(); setTransport(undefined); });

describe('useChat', () => {
  it('opens the chat session feed and polls while it has said nothing', async () => {
    renderHook(() => useChat('s1'), { wrapper });
    await tick(0);
    expect(sources).toHaveLength(1);
    expect(last().url).toBe('/api/studio/chat/sessions/s1/events');
    await tick(7000);
    expect(messages()).toBeGreaterThanOrEqual(3); // the 3 s poll, because no feed event came
  });

  it('stops polling once the feed speaks, and reads again only when an event arrives', async () => {
    renderHook(() => useChat('s1'), { wrapper });
    await tick(0);
    last().emit('open');
    last().emit('state', '{"status":"open","pending":false}');
    await tick(200);
    const m = messages();
    const p = proposals();
    await tick(60_000);
    expect(messages()).toBe(m);
    expect(proposals()).toBe(p);
    last().emit('message', '{"id":5,"role":"assistant"}');
    await tick(200);
    expect(messages()).toBe(m + 1);
    expect(proposals()).toBe(p + 1);
    await tick(60_000);
    expect(messages()).toBe(m + 1); // no loop: a read is not an event
  });

  it('falls back to polling when the feed drops, and never shows an error for it', async () => {
    const { result } = renderHook(() => useChat('s1'), { wrapper });
    await tick(0);
    last().emit('state');
    await tick(200);
    const before = messages();
    last().emit('error');
    await tick(7000);
    expect(messages()).toBeGreaterThan(before + 1);
    expect(result.current.thread.isError).toBe(false);
  });

  it('still polls when the feed can never open (no live updates for this user)', async () => {
    const none = ({ children }: { readonly children: ReactNode }) => (
      <QueryClientProvider client={client}>
        <LiveContext value={{ state: { status: 'off', attempt: 0, lastFreshAt: undefined }, subscribe: () => () => undefined, retry: () => undefined, createSource: undefined }}>{children}</LiveContext>
      </QueryClientProvider>
    );
    renderHook(() => useChat('s1'), { wrapper: none });
    await tick(7000);
    expect(messages()).toBeGreaterThanOrEqual(3);
  });
});
