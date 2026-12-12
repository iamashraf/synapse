import { act, renderHook } from '@testing-library/react';
import { createElement, type ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useCallLive } from './callLive';
import { LiveContext, type EventSourceLike } from './LiveProvider';

class Source implements EventSourceLike {
  readonly listeners = new Map<string, (event: MessageEvent<string>) => void>();
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void { this.listeners.set(type, listener); }
  close(): void { return undefined; }
  emit(type: string): void { this.listeners.get(type)?.(new MessageEvent<string>(type, { data: '{}' })); }
}

const middle = () => 0.5;
afterEach(() => { vi.useRealTimers(); });

describe('useCallLive reset frame', () => {
  it('reconnects after a back-off, not at once', () => {
    vi.useFakeTimers();
    const sources: Source[] = [];
    const createSource = () => { const s = new Source(); sources.push(s); return s; };
    const wrapper = ({ children }: { children: ReactNode }) => createElement(LiveContext, { value: { state: { status: 'open', attempt: 0, lastFreshAt: undefined }, subscribe: () => () => undefined, retry: () => undefined, createSource, feedSource: createSource } }, children);
    const { result } = renderHook(() => useCallLive('c1', true, middle), { wrapper });
    expect(sources).toHaveLength(1);
    act(() => { sources[0]?.emit('reset'); });
    expect(sources).toHaveLength(1);
    expect(result.current.status).toBe('reconnecting');
    act(() => { vi.advanceTimersByTime(1000); });
    expect(sources).toHaveLength(2);
  });
});
