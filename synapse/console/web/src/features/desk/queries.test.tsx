import { QueryClientProvider } from '@tanstack/react-query';
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { testQueryClient } from '@/test/helpers';
import { useBeatLimited, useHeartbeat, useLeaving, useOffers, useServerPresence } from './queries';

let client = testQueryClient();
const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
const reply = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }));

describe('useOffers', () => {
  it('keeps polling while the tab is hidden, so a backgrounded desk still hears an offer', () => {
    client = testQueryClient();
    setTransport(() => reply({ offers: [] }));
    renderHook(() => useOffers(true), { wrapper });
    const options = client.getQueryCache().getAll()[0]?.observers[0]?.options;
    expect(options?.refetchIntervalInBackground).toBe(true);
    setTransport(undefined);
  });
});

describe('useHeartbeat', () => {
  beforeEach(() => { vi.useFakeTimers(); client = testQueryClient(); });
  afterEach(() => { vi.useRealTimers(); setTransport(undefined); });

  it('beats at once and then on the interval, and stops when switched off or unmounted', async () => {
    const seen: string[] = [];
    setTransport((request) => { seen.push(`${request.method} ${request.url}`); return Promise.resolve(new Response('{"ok":true}', { status: 200, headers: { 'Content-Type': 'application/json' } })); });
    const { rerender, unmount } = renderHook(({ on }) => { useHeartbeat(on, 1000); }, { initialProps: { on: true }, wrapper });
    await vi.advanceTimersByTimeAsync(2500);
    expect(seen.length).toBe(3);
    expect(seen.every((s) => s.startsWith('POST') && s.includes('/api/agent/heartbeat'))).toBe(true);
    rerender({ on: false });
    await vi.advanceTimersByTimeAsync(3000);
    expect(seen.length).toBe(3);
    unmount();
  });
  it('never beats while offline', async () => {
    const seen: string[] = [];
    setTransport((request) => { seen.push(request.url); return Promise.resolve(new Response('{}', { status: 200 })); });
    renderHook(() => { useHeartbeat(false, 1000); }, { wrapper });
    await vi.advanceTimersByTimeAsync(5000);
    expect(seen).toEqual([]);
  });
  it('keeps beating after a failed beat', async () => {
    let calls = 0;
    setTransport(() => { calls += 1; return Promise.resolve(new Response('{"error":{"code":"x","message":"x"}}', { status: 503 })); });
    renderHook(() => { useHeartbeat(true, 1000); }, { wrapper });
    await vi.advanceTimersByTimeAsync(2500);
    expect(calls).toBe(3);
  });
  it('notes a rate-limited beat, retries it at the next tick, and clears the note once a beat is accepted', async () => {
    const answers = [429, 429, 200];
    let calls = 0;
    setTransport(() => {
      calls += 1;
      const status = answers.shift() ?? 200;
      return Promise.resolve(status === 429
        ? new Response('{"error":{"code":"rate_limited","message":"x"}}', { status, headers: { 'Content-Type': 'application/json', 'Retry-After': '60' } })
        : new Response('{"ok":true,"presence":"ready","reason":null}', { status, headers: { 'Content-Type': 'application/json' } }));
    });
    const { result } = renderHook(() => { useHeartbeat(true, 1000); return useBeatLimited(); }, { wrapper });
    await vi.advanceTimersByTimeAsync(10);
    expect(result.current).toBe(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(calls).toBe(2);
    expect(result.current).toBe(true);
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(10);
    expect(calls).toBe(3);
    expect(result.current).toBe(false);
  });
  it('stores each accepted reply with a rising sequence number and ignores one it cannot parse', async () => {
    const bodies = [{ ok: true, presence: 'ready', reason: null }, { ok: true, presence: 'weird', reason: null }, { ok: true, presence: 'not_ready', reason: 'missed_offer' }];
    setTransport(() => reply(bodies.shift()));
    const { result } = renderHook(() => { useHeartbeat(true, 1000); return useServerPresence(); }, { wrapper });
    await vi.advanceTimersByTimeAsync(0);
    const first = result.current;
    expect(first).toMatchObject({ presence: 'ready', reason: null });
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(10);
    expect(result.current).toBe(first);
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(10);
    expect(result.current).toMatchObject({ presence: 'not_ready', reason: 'missed_offer' });
    expect(result.current?.seq).toBeGreaterThan(first?.seq ?? 0);
  });
});

describe('useLeaving and the page id', () => {
  beforeEach(() => { vi.useFakeTimers(); client = testQueryClient(); });
  afterEach(() => { vi.useRealTimers(); setTransport(undefined); });

  const pageOf = (body: string | undefined) => (JSON.parse(body ?? '{}') as { page?: unknown }).page;

  it('beats and leaves with one page id, then a page kept for back/forward beats with a new one', async () => {
    const sent: { url: string; page: unknown; keepalive: boolean | undefined }[] = [];
    setTransport((request) => {
      sent.push({ url: request.url, page: pageOf(request.body), keepalive: request.keepalive });
      return reply(request.url.endsWith('/leaving') ? { ok: true } : { ok: true, presence: 'ready', reason: null });
    });
    renderHook(() => { useHeartbeat(true, 1000); useLeaving(true); }, { wrapper });
    await vi.advanceTimersByTimeAsync(0);
    window.dispatchEvent(new Event('pagehide'));
    await vi.advanceTimersByTimeAsync(1000);
    const [first, leave, next] = sent;
    expect(first?.page).toMatch(/^[0-9a-f]{32}$/);
    expect(leave).toEqual({ url: '/api/agent/leaving', page: first?.page, keepalive: true });
    expect(next?.url).toBe('/api/agent/heartbeat');
    expect(next?.page).toMatch(/^[0-9a-f]{32}$/);
    expect(next?.page).not.toBe(first?.page);
  });

  it('posts nothing while off, and stops listening when switched off', async () => {
    const sent: string[] = [];
    setTransport((request) => { sent.push(request.url); return reply({ ok: true }); });
    const { rerender } = renderHook(({ on }) => { useLeaving(on); }, { initialProps: { on: false }, wrapper });
    window.dispatchEvent(new Event('pagehide'));
    rerender({ on: true });
    rerender({ on: false });
    window.dispatchEvent(new Event('pagehide'));
    await vi.advanceTimersByTimeAsync(10);
    expect(sent).toEqual([]);
  });
});

/** BroadcastChannel as the browser runs it: a post reaches every other open channel of that name, never the sender. */
class FakeChannel {
  static open: FakeChannel[] = [];
  private listeners: ((event: MessageEvent) => void)[] = [];
  constructor(readonly name: string) { FakeChannel.open.push(this); }
  postMessage(data: unknown): void {
    for (const other of FakeChannel.open) {
      if (other !== this && other.name === this.name) queueMicrotask(() => { for (const l of other.listeners) l(new MessageEvent('message', { data })); });
    }
  }
  addEventListener(_type: string, listener: (event: MessageEvent) => void): void { this.listeners.push(listener); }
  removeEventListener(_type: string, listener: (event: MessageEvent) => void): void { this.listeners = this.listeners.filter((l) => l !== listener); }
  close(): void { FakeChannel.open = FakeChannel.open.filter((c) => c !== this); }
}

describe('another tab of the desk closing', () => {
  beforeEach(() => { vi.useFakeTimers(); client = testQueryClient(); FakeChannel.open = []; vi.stubGlobal('BroadcastChannel', FakeChannel); });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); setTransport(undefined); });

  const count = () => {
    const urls: string[] = [];
    setTransport((request) => { urls.push(request.url); return reply(request.url.endsWith('/leaving') ? { ok: true } : { ok: true, presence: 'ready', reason: null }); });
    return urls;
  };
  const beatsIn = (urls: string[]) => urls.filter((u) => u === '/api/agent/heartbeat').length;

  it('makes this tab beat at once, not at its next interval', async () => {
    const urls = count();
    renderHook(() => { useHeartbeat(true, 15_000); }, { wrapper });
    await vi.advanceTimersByTimeAsync(0);
    expect(beatsIn(urls)).toBe(1);
    const otherTab = new FakeChannel('synapse-desk');
    otherTab.postMessage({ tab: 'another-tab' });
    await vi.advanceTimersByTimeAsync(0);
    expect(beatsIn(urls)).toBe(2);
  });

  it('tells the other tabs on its own close, and does not beat for its own message', async () => {
    const urls = count();
    const heard: unknown[] = [];
    const otherTab = new FakeChannel('synapse-desk');
    otherTab.addEventListener('message', (event) => { heard.push(event.data); });
    renderHook(() => { useHeartbeat(true, 15_000); useLeaving(true); }, { wrapper });
    await vi.advanceTimersByTimeAsync(0);
    window.dispatchEvent(new Event('pagehide'));
    await vi.advanceTimersByTimeAsync(0);
    expect(heard).toHaveLength(1);
    expect(urls.filter((u) => u === '/api/agent/leaving')).toHaveLength(1);
    expect(beatsIn(urls)).toBe(1);
  });

  it('closes its channel on unmount', async () => {
    count();
    const { unmount } = renderHook(() => { useHeartbeat(true, 15_000); }, { wrapper });
    await vi.advanceTimersByTimeAsync(0);
    expect(FakeChannel.open).toHaveLength(1);
    unmount();
    expect(FakeChannel.open).toHaveLength(0);
  });

  it('still sends leaving where the browser has no BroadcastChannel', async () => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const urls = count();
    renderHook(() => { useHeartbeat(true, 15_000); useLeaving(true); }, { wrapper });
    window.dispatchEvent(new Event('pagehide'));
    await vi.advanceTimersByTimeAsync(0);
    expect(urls).toContain('/api/agent/leaving');
  });
});
