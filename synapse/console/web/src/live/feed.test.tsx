import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LiveContext, MAX_ATTEMPTS, type EventSourceLike, type SourceFactory } from './LiveProvider';
import { SIGNAL_MS, useFeed } from './feed';

type Listener = (event: MessageEvent<string>) => void;
class FakeSource implements EventSourceLike {
  readonly listeners = new Map<string, Listener[]>();
  closed = false;
  constructor(readonly url: string) {}
  addEventListener(type: string, listener: Listener): void { this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]); }
  close(): void { this.closed = true; }
  emit(type: string, data = '{}', lastEventId = ''): void {
    const event = new MessageEvent<string>(type, { data, lastEventId });
    act(() => { this.listeners.get(type)?.forEach((listener) => { listener(event); }); });
  }
}

let sources: FakeSource[];
const create: SourceFactory = (url) => { const s = new FakeSource(url); sources.push(s); return s; };
const last = () => (sources.at(-1) ?? new FakeSource(''));
const wrapper = ({ children }: { readonly children: ReactNode }) => (
  <LiveContext value={{ state: { status: 'open', attempt: 0, lastFreshAt: undefined }, subscribe: () => () => undefined, retry: () => undefined, createSource: create, feedSource: create }}>{children}</LiveContext>
);
const EVENTS = ['message', 'state'] as const;
const URL = '/api/studio/chat/sessions/s1/events';
const settle = () => { act(() => { vi.advanceTimersByTime(SIGNAL_MS + 1); }); };

beforeEach(() => { sources = []; vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

describe('useFeed', () => {
  it('opens one stream, asks the screen to read once on open, and is live only after the first feed event', () => {
    const onSignal = vi.fn();
    const { result } = renderHook(() => useFeed(URL, EVENTS, onSignal), { wrapper });
    expect(sources).toHaveLength(1);
    expect(last().url).toBe(URL);
    last().emit('open');
    settle();
    expect(onSignal).toHaveBeenCalledTimes(1);
    expect(result.current).toBe(false); // an open with no feed event could be any stream: keep polling
    last().emit('state');
    expect(result.current).toBe(true);
  });

  it('asks for one read per burst of events, and none for an event it did not ask for', () => {
    const onSignal = vi.fn();
    renderHook(() => useFeed(URL, EVENTS, onSignal), { wrapper });
    last().emit('open');
    last().emit('state');
    last().emit('message');
    settle();
    expect(onSignal).toHaveBeenCalledTimes(1);
    last().emit('other');
    settle();
    expect(onSignal).toHaveBeenCalledTimes(1);
    last().emit('message');
    settle();
    expect(onSignal).toHaveBeenCalledTimes(2);
  });

  it('does not loop: a re-render with the same arguments opens nothing and signals nothing', () => {
    const onSignal = vi.fn();
    const { rerender } = renderHook(() => useFeed(URL, EVENTS, onSignal), { wrapper });
    last().emit('open');
    settle();
    for (let i = 0; i < 5; i += 1) rerender();
    settle();
    vi.advanceTimersByTime(60_000);
    expect(sources).toHaveLength(1);
    expect(onSignal).toHaveBeenCalledTimes(1);
  });

  it('on an error it is not live, polls again at once, and reconnects with back-off and a fresh read', () => {
    const onSignal = vi.fn();
    const { result } = renderHook(() => useFeed(URL, EVENTS, onSignal, () => 0.5), { wrapper });
    last().emit('open');
    last().emit('state');
    expect(result.current).toBe(true);
    last().emit('error');
    expect(result.current).toBe(false);
    expect(last().closed).toBe(true);
    expect(sources).toHaveLength(1);
    act(() => { vi.advanceTimersByTime(1000); });
    expect(sources).toHaveLength(2);
    last().emit('open');
    settle();
    expect(onSignal).toHaveBeenCalledTimes(2); // open and state of the first stream as one read, then the reconnect's open
  });

  it('gives up after MAX_ATTEMPTS failures in a row: never live, no more connections, no error thrown', () => {
    const { result } = renderHook(() => useFeed(URL, EVENTS, vi.fn(), () => 0.5), { wrapper });
    for (let i = 0; i < MAX_ATTEMPTS + 3; i += 1) {
      last().emit('error');
      act(() => { vi.advanceTimersByTime(40_000); });
    }
    expect(sources).toHaveLength(MAX_ATTEMPTS);
    expect(result.current).toBe(false);
    act(() => { vi.advanceTimersByTime(600_000); });
    expect(sources).toHaveLength(MAX_ATTEMPTS);
  });

  it('a good connection resets the failure count', () => {
    renderHook(() => useFeed(URL, EVENTS, vi.fn(), () => 0.5), { wrapper });
    for (let round = 0; round < 3; round += 1) {
      for (let i = 0; i < MAX_ATTEMPTS - 2; i += 1) { last().emit('error'); act(() => { vi.advanceTimersByTime(40_000); }); }
      last().emit('open');
    }
    expect(sources.length).toBeGreaterThan(MAX_ATTEMPTS);
    last().emit('error');
    act(() => { vi.advanceTimersByTime(40_000); });
    expect(sources.length).toBeGreaterThan(MAX_ATTEMPTS + 1);
  });

  it('bye reconnects at once without counting as a failure, and resumes from the last event id', () => {
    const { result } = renderHook(() => useFeed(URL, EVENTS, vi.fn()), { wrapper });
    last().emit('open');
    last().emit('message', '{"id":4}', '4');
    last().emit('bye');
    expect(result.current).toBe(false);
    expect(last().closed).toBe(true);
    act(() => { vi.advanceTimersByTime(1); });
    expect(sources).toHaveLength(2);
    expect(last().url).toBe(`${URL}?last_event_id=4`);
  });

  it.each(['end', 'revoked'])('%s closes for good and does not reconnect', (name) => {
    const { result } = renderHook(() => useFeed(URL, EVENTS, vi.fn()), { wrapper });
    last().emit('state');
    last().emit(name);
    expect(result.current).toBe(false);
    expect(last().closed).toBe(true);
    act(() => { vi.advanceTimersByTime(600_000); });
    expect(sources).toHaveLength(1);
  });

  it('a null url never connects and is never live', () => {
    const off = renderHook(() => useFeed(null, EVENTS, vi.fn()), { wrapper });
    expect(sources).toHaveLength(0);
    expect(off.result.current).toBe(false);
  });

  it('follows a feed for a user who has no call stream (an admin has no calls.read)', () => {
    const admin = ({ children }: { readonly children: ReactNode }) => (
      <LiveContext value={{ state: { status: 'off', attempt: 0, lastFreshAt: undefined }, subscribe: () => () => undefined, retry: () => undefined, createSource: undefined, feedSource: create }}>{children}</LiveContext>
    );
    renderHook(() => useFeed(URL, EVENTS, vi.fn()), { wrapper: admin });
    expect(sources).toHaveLength(1);
  });

  it('with no provider and no EventSource in the browser it does nothing', () => {
    const { result } = renderHook(() => useFeed(URL, EVENTS, vi.fn()));
    expect(result.current).toBe(false);
  });

  it('closes the stream on unmount and when the url changes, and a pending signal is dropped', () => {
    const onSignal = vi.fn();
    const { rerender, unmount } = renderHook(({ url }) => useFeed(url, EVENTS, onSignal), { wrapper, initialProps: { url: URL } });
    const first = last();
    first.emit('open');
    rerender({ url: '/api/studio/chat/sessions/s2/events' });
    expect(first.closed).toBe(true);
    expect(sources).toHaveLength(2);
    settle();
    expect(onSignal).not.toHaveBeenCalled();
    const second = last();
    unmount();
    expect(second.closed).toBe(true);
  });

  it('uses the latest callback without reconnecting', () => {
    const a = vi.fn();
    const b = vi.fn();
    const { rerender } = renderHook(({ cb }) => useFeed(URL, EVENTS, cb), { wrapper, initialProps: { cb: a } });
    rerender({ cb: b });
    last().emit('state');
    settle();
    expect(sources).toHaveLength(1);
    expect(a).not.toHaveBeenCalled();
    expect(b).toHaveBeenCalledTimes(1);
  });

  it('components that follow the same url share one stream, one read per event, and the stream closes with the last of them', () => {
    const a = vi.fn();
    const b = vi.fn();
    const first = renderHook(() => useFeed(URL, EVENTS, a), { wrapper });
    last().emit('state');
    const second = renderHook(() => useFeed(URL, EVENTS, b), { wrapper });
    expect(sources).toHaveLength(1);
    expect(second.result.current).toBe(true); // it joins a stream that is already delivering
    last().emit('message');
    settle();
    expect(a).toHaveBeenCalledTimes(1);
    expect(b).not.toHaveBeenCalled(); // both read the same data: one is asked
    first.unmount();
    expect(last().closed).toBe(false);
    last().emit('message');
    settle();
    expect(b).toHaveBeenCalledTimes(1);
    second.unmount();
    expect(last().closed).toBe(true);
  });

  it('a stream that gave up is tried afresh by the next component that mounts', () => {
    const one = renderHook(() => useFeed(URL, EVENTS, vi.fn(), () => 0.5), { wrapper });
    for (let i = 0; i < MAX_ATTEMPTS; i += 1) { last().emit('error'); act(() => { vi.advanceTimersByTime(40_000); }); }
    const count = sources.length;
    renderHook(() => useFeed(URL, EVENTS, vi.fn()), { wrapper });
    expect(sources).toHaveLength(count + 1);
    one.unmount();
  });
});

