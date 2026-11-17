import { renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport } from '@/api';
import { useHeartbeat } from './queries';

describe('useHeartbeat', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); setTransport(undefined); });

  it('beats at once and then on the interval, and stops when switched off or unmounted', async () => {
    const seen: string[] = [];
    setTransport((request) => { seen.push(`${request.method} ${request.url}`); return Promise.resolve(new Response('{"ok":true}', { status: 200, headers: { 'Content-Type': 'application/json' } })); });
    const { rerender, unmount } = renderHook(({ on }) => { useHeartbeat(on, 1000); }, { initialProps: { on: true } });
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
    renderHook(() => { useHeartbeat(false, 1000); });
    await vi.advanceTimersByTimeAsync(5000);
    expect(seen).toEqual([]);
  });
  it('keeps beating after a failed beat', async () => {
    let calls = 0;
    setTransport(() => { calls += 1; return Promise.resolve(new Response('{"error":{"code":"x","message":"x"}}', { status: 503 })); });
    renderHook(() => { useHeartbeat(true, 1000); });
    await vi.advanceTimersByTimeAsync(2500);
    expect(calls).toBe(3);
  });
});
