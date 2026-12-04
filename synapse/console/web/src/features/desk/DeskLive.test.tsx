import { act, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setTransport, type AcceptHandoff, type Offer } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser } from '@/api/fixtures/control';
import userEvent from '@testing-library/user-event';
import { fixtureAccept, resetFixtureDesk, setFixtureDeskDelay } from '@/api/fixtures/desk';
import { LiveProvider, type EventSourceLike } from '@/live';
import { transcriptTestIds } from '@/ui';
import { idleSource, renderApp, renderWithProviders } from '@/test/helpers';
import { ActiveCall } from './ActiveCall';
import { OfferCard } from './OfferCard';
import { VoiceError } from './voice';
import { deskTestIds } from './testIds';

type Listener = (event: MessageEvent<string>) => void;
class FakeSource implements EventSourceLike {
  readonly listeners = new Map<string, Listener[]>();
  closed = false;
  addEventListener(type: string, listener: Listener): void { this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]); }
  close(): void { this.closed = true; }
  emit(type: string, data: unknown = ''): void {
    const event = new MessageEvent<string>(type, { data: typeof data === 'string' ? data : JSON.stringify(data) });
    act(() => { this.listeners.get(type)?.forEach((listener) => { listener(event); }); });
  }
}

const chat: AcceptHandoff = { eid: 'b2c3d4e5f6a1', state: 'accepted', room: 'call-k1c7', identity: 'agent-human-ava', kind: 'chat', history: [], historyDropped: 0 };
const snapshot = { transcript: [{ at: '2026-11-14T10:00:00Z', who: 'caller', text: 'is that a person now?', seq: 1, truncated: false, final: true }], partials: [], speaking: {} };
let live: FakeSource;
let urls: string[];
const factory = (url: string) => { urls.push(url); return url.endsWith('/live') ? live : idleSource; };

function showActive() {
  setFixtureUser('agent'); resetFixtureDesk(); fixtureAccept('b2c3d4e5f6a1');
  live = new FakeSource(); urls = [];
  return renderWithProviders(<LiveProvider enabled createSource={factory}><ActiveCall callId="k1c7" handoff={chat} joinVoice={() => Promise.reject(new VoiceError('failed'))} onWrapUp={() => undefined} onHandedBack={() => undefined} /></LiveProvider>);
}

afterEach(() => { vi.useRealTimers(); });

describe('desk: the active call follows /api/calls/{id}/live', () => {
  it('shows the snapshot and the caller-speaking row, and stops the transcript re-read once the stream carries it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const reads: string[] = [];
    setTransport(async (req) => { if (req.url === '/api/calls/k1c7') reads.push(req.url); return fixtureTransport(req); });
    showActive();
    expect(urls).toContain('/api/calls/k1c7/live');
    await waitFor(() => { expect(reads.length).toBeGreaterThan(0); });
    live.emit('open');
    live.emit('snapshot', { ...snapshot, speaking: { caller: true } });
    expect(within(screen.getByRole('log')).getByText('is that a person now?')).toBeTruthy();
    expect(screen.getByTestId(transcriptTestIds.listening)).toBeTruthy();
    const before = reads.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
    expect(reads.length).toBe(before);
  });

  it('streams a caller partial with its held marker', () => {
    showActive();
    live.emit('snapshot', snapshot);
    live.emit('call.transcript_partial', { id: 'k1c7', at: 'x', who: 'caller', seg: 'c1', rev: 1, text: 'my number is', held: true, channel: 'chat+voice' });
    const row = screen.getByTestId(transcriptTestIds.partial);
    expect(within(row).getByText('Hearing')).toBeTruthy();
    expect(row.textContent).toContain('(number being heard)');
  });

  it('on revoked hides the transcript with a calm message and closes the stream', () => {
    showActive();
    live.emit('snapshot', snapshot);
    live.emit('revoked', {});
    expect(screen.queryByRole('log')).toBeNull();
    expect(screen.getByTestId(deskTestIds.revoked).textContent).toBe('This call is no longer yours, so its transcript is hidden.');
    expect(live.closed).toBe(true);
  });
});

describe('desk: in the real app tree', () => {
  it('the agent desk opens the live stream for the first offer, then for the accepted call', async () => {
    setFixtureUser('agent'); setFixtureDeskDelay(0); resetFixtureDesk();
    live = new FakeSource(); urls = [];
    const user = userEvent.setup();
    renderApp('/desk', { createSource: factory });
    await screen.findByText('You are offline');
    await user.click(screen.getByRole('button', { name: 'Ready' }));
    const offers = await screen.findAllByTestId(deskTestIds.offer);
    await waitFor(() => { expect(urls.filter((u) => u.endsWith('/live'))).toHaveLength(1); }); // one card follows, not each
    const chat = offers.find((o) => within(o).queryByText('Chat'));
    if (!chat) throw new Error('no chat offer');
    await user.click(within(chat).getByRole('button', { name: 'Accept' }));
    await screen.findByTestId(deskTestIds.active);
    await waitFor(() => { expect(urls.at(-1)).toMatch(/^\/api\/calls\/[^/]+\/live$/); });
  });
});

describe('desk: an offered call shows its live transcript beside Accept and Decline', () => {
  const offer: Offer = { eid: 'a1b2c3d4e5f6', callId: 'c-1', priority: 'normal', trigger: 'asked', reason: 'wants a person', offerExpires: 2000, summary: 'card', kind: 'voice' };
  const show = (follow: boolean) => {
    live = new FakeSource(); urls = [];
    return renderWithProviders(<LiveProvider enabled createSource={factory}><OfferCard offer={offer} now={1_000_000} busy={false} onAccept={() => undefined} onDecline={() => undefined} follow={follow} /></LiveProvider>);
  };

  it('opens the stream for a followed card and shows nothing until the snapshot, so Accept never waits on it', () => {
    show(true);
    expect(urls).toContain('/api/calls/c-1/live');
    expect(screen.queryByTestId(deskTestIds.offerLive)).toBeNull();
    expect(screen.getByRole('button', { name: 'Accept' })).toBeTruthy();
    live.emit('snapshot', snapshot);
    live.emit('call.transcript_partial', { id: 'c-1', at: 'x', who: 'agent', seg: 'a1', rev: 1, text: 'Let me check', held: false, channel: 'voice' });
    const panel = screen.getByTestId(deskTestIds.offerLive);
    expect(within(panel).getByText('Speaking')).toBeTruthy();
  });

  it('opens no stream for a card that is not followed', () => {
    show(false);
    expect(urls.filter((u) => u.endsWith('/live'))).toEqual([]);
  });

  it('says so calmly when the offer is revoked', () => {
    show(true);
    live.emit('snapshot', snapshot);
    live.emit('revoked', {});
    expect(screen.queryByRole('log')).toBeNull();
    expect(screen.getByTestId(deskTestIds.revoked)).toBeTruthy();
  });
});
