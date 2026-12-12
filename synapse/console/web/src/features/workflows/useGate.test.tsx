import { QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { LiveContext, type EventSourceLike } from '@/live/LiveProvider';
import { testQueryClient } from '@/test/helpers';
import { useGate } from './queries';

type Listener = (event: MessageEvent<string>) => void;
class FakeSource implements EventSourceLike {
  readonly listeners = new Map<string, Listener[]>();
  closed = false;
  constructor(readonly url: string) {}
  addEventListener(type: string, listener: Listener): void { this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]); }
  close(): void { this.closed = true; }
  emit(type: string, data = '{"version":"v001","status":"running"}'): void {
    const event = new MessageEvent<string>(type, { data });
    act(() => { this.listeners.get(type)?.forEach((listener) => { listener(event); }); });
  }
}

let client = testQueryClient();
let sources: FakeSource[];
let status: string;
let reads: number;
const report = { checks: [], model_eval: 'pending', red_team_status: 'none' };
const wrapper = ({ children }: { readonly children: ReactNode }) => (
  <QueryClientProvider client={client}>
    <LiveContext value={{ state: { status: 'open', attempt: 0, lastFreshAt: undefined }, subscribe: () => () => undefined, retry: () => undefined, createSource: undefined, feedSource: (url) => { const s = new FakeSource(url); sources.push(s); return s; } }}>{children}</LiveContext>
  </QueryClientProvider>
);
const last = () => sources.at(-1) ?? new FakeSource('');
const tick = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };

beforeEach(() => {
  vi.useFakeTimers();
  client = testQueryClient();
  sources = [];
  status = 'running';
  reads = 0;
  setTransport(() => {
    reads += 1;
    return Promise.resolve(new Response(JSON.stringify({ version: 'v001', status, at: '2026-12-12T10:00:00Z', report }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
  });
});
afterEach(() => { vi.useRealTimers(); setTransport(undefined); });

describe('useGate', () => {
  it('follows the version gate feed while the gate is queued or running, and polls until the feed speaks', async () => {
    renderHook(() => useGate('agent', 'a_one', 'v001'), { wrapper });
    await tick(0);
    expect(sources).toHaveLength(1);
    expect(last().url).toBe('/api/studio/blocks/agent/a_one/versions/v001/gate/events');
    await tick(7000);
    expect(reads).toBeGreaterThanOrEqual(3); // the existing 3 s poll
  });

  it('stops polling once the feed speaks and reads the report once per event, never in a loop', async () => {
    renderHook(() => useGate('agent', 'a_one', 'v001'), { wrapper });
    await tick(0);
    last().emit('open');
    last().emit('gate.started');
    await tick(200);
    const before = reads;
    await tick(60_000);
    expect(reads).toBe(before);
    last().emit('gate.progress');
    await tick(200);
    expect(reads).toBe(before + 1);
    await tick(60_000);
    expect(reads).toBe(before + 1);
  });

  it('closes the feed when the gate settles and reads the settled report once', async () => {
    const { result } = renderHook(() => useGate('agent', 'a_one', 'v001'), { wrapper });
    await tick(0);
    last().emit('gate.started');
    await tick(200);
    status = 'passed';
    last().emit('gate.settled', '{"version":"v001","status":"passed"}');
    await tick(200);
    expect(result.current.data?.status).toBe('passed');
    expect(last().closed).toBe(true);
    const before = reads;
    await tick(60_000);
    expect(reads).toBe(before);
  });

  it('opens no feed for a gate that is already settled', async () => {
    status = 'passed';
    renderHook(() => useGate('agent', 'a_one', 'v001'), { wrapper });
    await tick(7000);
    expect(sources).toHaveLength(0);
  });

  it('polls again when the feed drops, with no error shown', async () => {
    const { result } = renderHook(() => useGate('agent', 'a_one', 'v001'), { wrapper });
    await tick(0);
    last().emit('gate.started');
    await tick(200);
    const before = reads;
    last().emit('error');
    await tick(7000);
    expect(reads).toBeGreaterThan(before + 1);
    expect(result.current.isError).toBe(false);
  });
});
