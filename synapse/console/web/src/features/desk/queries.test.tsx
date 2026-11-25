import { QueryClientProvider } from '@tanstack/react-query';
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { testQueryClient } from '@/test/helpers';
import { useHeartbeat, useLeaving, useServerPresence } from './queries';

let client = testQueryClient();
const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
const reply = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }));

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
  it('stores each accepted reply with a rising sequence number and ignores one it cannot parse', async () => {
    const bodies = [{ ok: true, presence: 'ready', reason: null }, { ok: true, presence: 'weird', reason: null }, { ok: true, presence: 'not_ready', reason: 'missed_offer' }];
    setTransport(() => reply(bodies.shift()));
    const { result } = renderHook(() => { useHeartbeat(true, 1000); return useServerPresence(); }, { wrapper });
    await vi.advanceTimersByTimeAsync(0);
    const first = result.current;
    expect(first).toMatchObject({ presence: 'ready', reason: null });
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(10); // the cache tells its observers on the next tick
    expect(result.current).toBe(first);
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(10); // the cache tells its observers on the next tick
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
