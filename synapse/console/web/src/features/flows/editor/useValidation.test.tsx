import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setTransport, type FlowGraph, type TransportRequest } from '@/api';
import { useValidation, VALIDATE_DEBOUNCE_MS } from './useValidation';

const graph = (id: string): FlowGraph => ({ schema: 1, flow: 'f', description: '', start: id, nodes: [{ id, type: 'end' }], edges: [] });
const answer = (message: string) => new Response(JSON.stringify({ ok: false, issues: [{ code: 'c', severity: 'error', message }], coverage: { edges: 0, covered: 0 } }), { status: 200 });

describe('useValidation', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); setTransport(undefined); });

  it('waits for edits to stop, then asks once for the last graph', async () => {
    const seen: string[] = [];
    setTransport((req: TransportRequest) => { seen.push(req.body ?? ''); return Promise.resolve(answer('m')); });
    const { result, rerender } = renderHook(({ g }) => useValidation(g, true), { initialProps: { g: graph('a') } });
    expect(result.current.status).toBe('checking');
    rerender({ g: graph('b') });
    await act(async () => { await vi.advanceTimersByTimeAsync(VALIDATE_DEBOUNCE_MS); });
    expect(seen).toHaveLength(1);
    expect(seen[0]).toContain('"b"');
    expect(result.current).toMatchObject({ status: 'done', current: true });
    expect(result.current.issues[0]?.message).toBe('m');
  });

  it('drops a slow answer for an old graph that arrives after a newer one', async () => {
    const waiting: ((r: Response) => void)[] = [];
    setTransport(() => new Promise<Response>((resolve) => { waiting.push(resolve); }));
    const { result, rerender } = renderHook(({ g }) => useValidation(g, true), { initialProps: { g: graph('a') } });
    await act(async () => { await vi.advanceTimersByTimeAsync(VALIDATE_DEBOUNCE_MS); });
    rerender({ g: graph('b') });
    await act(async () => { await vi.advanceTimersByTimeAsync(VALIDATE_DEBOUNCE_MS); });
    await act(async () => { waiting[1]?.(answer('new')); await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { waiting[0]?.(answer('old')); await vi.advanceTimersByTimeAsync(0); });
    expect(result.current.issues.map((i) => i.message)).toEqual(['new']);
  });

  it('says failed on an error and keeps the last issues; does nothing when disabled', async () => {
    let calls = 0;
    setTransport(() => { calls += 1; return Promise.resolve(new Response('{}', { status: 503 })); });
    const stable = graph('a');
    const { result } = renderHook(() => useValidation(stable, true));
    await act(async () => { await vi.advanceTimersByTimeAsync(VALIDATE_DEBOUNCE_MS); });
    expect(result.current).toMatchObject({ status: 'failed', current: false });
    renderHook(() => useValidation(stable, false));
    await act(async () => { await vi.advanceTimersByTimeAsync(VALIDATE_DEBOUNCE_MS * 2); });
    expect(calls).toBe(1);
  });
});
