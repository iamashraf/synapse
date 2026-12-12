import { QueryClientProvider, useQuery } from '@tanstack/react-query';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiQuery, endpoints, request, setTransport } from '@/api';
import { callList, fixtureCalls, wireCall, wireCallList } from '@/api/fixtures/data';
import { setFixtureUser } from '@/api/fixtures/control';
import { testQueryClient } from '@/test/helpers';
import { LiveBanner } from './LiveBanner';
import { localClock } from './localTime';
import { LiveProvider, backoffMs, isLiveStale, useLiveEvents, type EventSourceLike } from './LiveProvider';
import { parseLiveEvent, type LiveEvent } from './events';

type Listener = (event: MessageEvent<string>) => void;

class FakeSource implements EventSourceLike {
  static instances: FakeSource[] = [];
  readonly listeners = new Map<string, Listener[]>();
  closed = false;
  constructor(readonly url: string) {
    FakeSource.instances.push(this);
  }
  addEventListener(type: string, listener: Listener): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  close(): void {
    this.closed = true;
  }
  emit(type: string, data = '', lastEventId = ''): void {
    const event = new MessageEvent<string>(type, { data, lastEventId });
    act(() => {
      this.listeners.get(type)?.forEach((listener) => { listener(event); });
    });
  }
}

afterEach(() => {
  FakeSource.instances = [];
  vi.useRealTimers();
});

const factory = (url: string) => new FakeSource(url);
const latest = () => {
  const source = FakeSource.instances.at(-1);
  if (!source) throw new Error('no source yet');
  return source;
};

function renderLive(children: React.ReactNode, enabled = true) {
  const queryClient = testQueryClient();
  const view = render(
    <QueryClientProvider client={queryClient}>
      <LiveProvider enabled={enabled} createSource={factory} now={() => Date.UTC(2026, 10, 13, 14, 2, 11)} random={() => 0.5}>
        <LiveBanner />
        {children}
      </LiveProvider>
    </QueryClientProvider>,
  );
  return { ...view, queryClient };
}

describe('isLiveStale', () => {
  it('is true while retrying and after giving up, false otherwise', () => {
    expect(isLiveStale('reconnecting')).toBe(true);
    expect(isLiveStale('stopped')).toBe(true);
    expect(isLiveStale('open')).toBe(false);
    expect(isLiveStale('off')).toBe(false);
    expect(isLiveStale('connecting')).toBe(false);
  });
});

describe('backoffMs', () => {
  it('follows 1, 2, 4, 8, 16 then 30 seconds', () => {
    const middle = () => 0.5;
    expect([1, 2, 3, 4, 5, 6, 7, 20].map((n) => backoffMs(n, middle))).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000]);
  });

  it('adds at most 20 percent jitter either way', () => {
    expect(backoffMs(3, () => 0)).toBe(3200);
    expect(backoffMs(3, () => 1)).toBe(4800);
  });
});

describe('parseLiveEvent', () => {
  it('parses a typed event', () => {
    expect(parseLiveEvent('queue.counts', '{"queue":"q-cards","waiting":3}')).toEqual({ type: 'queue.counts', queue: 'q-cards', waiting: 3 });
  });

  it('ignores an unknown name, bad JSON and a wrong shape instead of dying', () => {
    expect(parseLiveEvent('mystery', '{}')).toBeUndefined();
    expect(parseLiveEvent('queue.counts', 'not json')).toBeUndefined();
    expect(parseLiveEvent('queue.counts', '{"queue":1}')).toBeUndefined();
  });
});

describe('LiveProvider', () => {
  it('connects once, and shows no banner while it is open', () => {
    renderLive(null);
    expect(FakeSource.instances).toHaveLength(1);
    expect(latest().url).toBe('/api/events');
    latest().emit('open');
    expect(screen.queryByText('Live updates paused.')).toBeNull();
  });

  it('does not connect when disabled', () => {
    renderLive(null, false);
    expect(FakeSource.instances).toHaveLength(0);
  });

  it('shows the stale banner on an error, then reconnects with back-off and the last event id', () => {
    vi.useFakeTimers();
    renderLive(null);
    latest().emit('open');
    latest().emit('queue.counts', '{"queue":"q-cards","waiting":1}', '41');
    const first = latest();

    first.emit('error');
    expect(first.closed).toBe(true);
    expect(screen.getByRole('status').textContent).toContain('Live updates paused.');
    expect(screen.getByRole('status').textContent).toContain('Reconnecting (attempt 1).');
    expect(screen.getByRole('status').textContent).toContain(`Showing data from ${localClock(Date.UTC(2026, 10, 13, 14, 2, 11))}.`);
    expect(FakeSource.instances).toHaveLength(1);

    act(() => { vi.advanceTimersByTime(999); });
    expect(FakeSource.instances).toHaveLength(1);
    act(() => { vi.advanceTimersByTime(1); });
    expect(FakeSource.instances).toHaveLength(2);
    expect(latest().url).toBe('/api/events?last_event_id=41');

    latest().emit('error');
    expect(screen.getByRole('status').textContent).toContain('attempt 2');
    act(() => { vi.advanceTimersByTime(2000); });
    expect(FakeSource.instances).toHaveLength(3);

    latest().emit('open');
    expect(screen.queryByText('Live updates paused.')).toBeNull();
  });

  it('stops after 8 failed attempts in a row, and "Try again" starts over', () => {
    vi.useFakeTimers();
    renderLive(null);
    for (let n = 1; n <= 8; n++) {
      expect(FakeSource.instances).toHaveLength(n);
      latest().emit('error');
      act(() => { vi.advanceTimersByTime(30_000); });
    }
    expect(FakeSource.instances).toHaveLength(8);
    act(() => { vi.advanceTimersByTime(3_600_000); });
    expect(FakeSource.instances).toHaveLength(8);
    expect(screen.getByRole('status').textContent).toContain('Live updates stopped. The page may be out of date.');

    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(FakeSource.instances).toHaveLength(9);
    expect(screen.getByRole('status').textContent).toContain('Live updates paused.');

    latest().emit('open');
    for (let n = 1; n <= 7; n++) {
      latest().emit('error');
      act(() => { vi.advanceTimersByTime(30_000); });
    }
    expect(screen.queryByText('Live updates stopped.')).toBeNull();
    latest().emit('error');
    expect(screen.getByText('Live updates stopped.')).toBeTruthy();
  });

  it('stops with the reason when the server refuses another tab (429), and Try again clears it', async () => {
    const probe = vi.fn(() => Promise.resolve(429));
    render(
      <QueryClientProvider client={testQueryClient()}>
        <LiveProvider enabled createSource={factory} probe={probe} random={() => 0.5}>
          <LiveBanner />
        </LiveProvider>
      </QueryClientProvider>,
    );
    latest().emit('error');
    await act(async () => { await Promise.resolve(); });
    expect(probe).toHaveBeenCalledWith('/api/events');
    expect(screen.getByRole('status').textContent).toContain('Live updates are off in this tab.');
    expect(screen.getByRole('status').textContent).toContain('Close one, then try again.');
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(screen.getByRole('status').textContent).toContain('Live updates paused.');
  });

  it('keeps retrying when the probe sees anything but 429', async () => {
    const probe = vi.fn(() => Promise.resolve(503));
    render(
      <QueryClientProvider client={testQueryClient()}>
        <LiveProvider enabled createSource={factory} probe={probe} random={() => 0.5}>
          <LiveBanner />
        </LiveProvider>
      </QueryClientProvider>,
    );
    latest().emit('error');
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByRole('status').textContent).toContain('Reconnecting (attempt 1).');
  });

  it('closes its source when it unmounts', () => {
    const { unmount } = renderLive(null);
    const source = latest();
    unmount();
    expect(source.closed).toBe(true);
  });

  it('writes events into the Query cache: new calls go on top, ended calls are marked ended', async () => {
    setFixtureUser('supervisor');
    setTransport((req) => {
      expect(req.url).toBe('/api/calls?state=all');
      return Promise.resolve(new Response(JSON.stringify(wireCallList(callList(fixtureCalls)))));
    });
    function Calls() {
      const query = useQuery(apiQuery(endpoints.calls));
      return <ul>{query.data?.items.map((call) => <li key={call.id}>{`${call.id} ${call.state}`}</li>)}</ul>;
    }
    renderLive(<Calls />);
    await screen.findByText('a210 live');

    const [first] = fixtureCalls;
    if (!first) throw new Error('fixture has no calls');
    latest().emit('call.started', JSON.stringify(wireCall({ ...first, id: 'new1' })));
    await vi.waitFor(() => { expect(screen.getAllByRole('listitem')[0]?.textContent).toBe('new1 live'); });
    expect(screen.getAllByRole('listitem')[1]?.textContent).toBe('a210 live');

    latest().emit('call.ended', '{"id":"a210","at":"2026-11-13T14:03:00Z","reason":"hangup"}');
    await vi.waitFor(() => { expect(screen.getByText('a210 ended')).toBeTruthy(); });
  });

  it('refetches snapshot queries on reset', async () => {
    let served = 0;
    setTransport(() => {
      served += 1;
      return Promise.resolve(new Response(JSON.stringify(wireCallList(callList(fixtureCalls)))));
    });
    function Calls() {
      useQuery(apiQuery(endpoints.calls));
      return null;
    }
    renderLive(<Calls />);
    await vi.waitFor(() => { expect(served).toBe(1); });
    latest().emit('reset');
    await vi.waitFor(() => { expect(served).toBe(2); });
  });

  it('does not refetch a studio read on reset: the impact read writes an audit row', async () => {
    let served = 0;
    setTransport(() => {
      served += 1;
      return Promise.resolve(new Response(JSON.stringify({ agent: 'a', flows: [] })));
    });
    function Impact() {
      useQuery({ queryKey: ['studioImpact', 'agent', 'a'], queryFn: () => request(endpoints.calls) });
      return null;
    }
    renderLive(<Impact />);
    await vi.waitFor(() => { expect(served).toBe(1); });
    latest().emit('reset');
    await new Promise((r) => setTimeout(r, 50));
    expect(served).toBe(1);
  });

  it('hands offers and banners to subscribers', () => {
    const seen: LiveEvent[] = [];
    function Listener() {
      useLiveEvents((event) => { seen.push(event); });
      return null;
    }
    renderLive(<Listener />);
    latest().emit('offer', '{"escalationId":"e1","callId":"c1","expiresAt":5}');
    latest().emit('banner', '{"tone":"info","message":"Maintenance at 18:00"}');
    expect(seen.map((event) => event.type)).toEqual(['offer', 'banner']);
  });

  it('reads the kind of an offer when present, tolerates its absence, and drops a bad one', () => {
    expect(parseLiveEvent('offer', '{"escalationId":"e1","callId":"c1","expiresAt":5,"kind":"chat"}')).toEqual({ type: 'offer', escalationId: 'e1', callId: 'c1', expiresAt: 5, kind: 'chat' });
    expect(parseLiveEvent('offer', '{"escalationId":"e1","callId":"c1","expiresAt":5}')).toEqual({ type: 'offer', escalationId: 'e1', callId: 'c1', expiresAt: 5 });
    expect(parseLiveEvent('offer', '{"escalationId":"e1","callId":"c1","expiresAt":5,"kind":"sms"}')).toBeUndefined();
  });
});
