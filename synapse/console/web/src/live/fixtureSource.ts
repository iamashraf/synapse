/**
 * The fixture event source: a fake EventSource for fixture mode, so the wall, the queue and the
 * Disconnected banner can be shown with no backend. `dropFixtureStream()` simulates an outage.
 */
import { FIXTURE_NOW, fixtureCalls, wireCall } from '@/api/fixtures/data';
import type { EventSourceLike, SourceFactory } from './LiveProvider';

type Listener = (event: MessageEvent<string>) => void;

const TICK_MS = 6000;
const OPEN_DELAY_MS = 50;

const open = new Set<FixtureEventSource>();

class FixtureEventSource implements EventSourceLike {
  private readonly listeners = new Map<string, Listener[]>();
  private readonly timers: ReturnType<typeof setTimeout>[] = [];
  private sequence = 0;
  private waiting = 2;

  constructor() {
    open.add(this);
    this.timers.push(
      setTimeout(() => {
        this.emit('open', '');
        this.timers.push(setInterval(() => { this.tick(); }, TICK_MS));
      }, OPEN_DELAY_MS),
    );
  }

  addEventListener(type: string, listener: Listener): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close(): void {
    this.timers.forEach((timer) => {
      clearTimeout(timer);
      clearInterval(timer);
    });
    open.delete(this);
  }

  fail(): void {
    this.emit('error', '');
  }

  /** Five beats, repeated: a call starts, moves a step, hears a turn, ends; then the queue changes. */
  private tick(): void {
    this.sequence += 1;
    const beat = this.sequence % 5;
    const id = `live-${String(this.sequence - (beat === 0 ? 4 : beat - 1))}`;
    const at = new Date(FIXTURE_NOW + this.sequence * TICK_MS).toISOString();
    switch (beat) {
      case 1: {
        const first = fixtureCalls[0];
        if (first) this.emit('call.started', JSON.stringify(wireCall({ ...first, id, state: 'live', step: 'greet', stepType: 'say', agent: null, traceId: null, startedAt: at, stepEnteredAt: at })));
        return;
      }
      case 2:
        this.emit('call.step', JSON.stringify({ id, step: 'ask_card', event: 'done', at }));
        return;
      case 3:
        this.emit('call.transcript', JSON.stringify({ id, at, who: 'caller', text: 'I lost my card.' }));
        return;
      case 4:
        this.emit('call.ended', JSON.stringify({ id, at, reason: 'hangup' }));
        return;
      default:
        this.waiting = (this.waiting + 1) % 5;
        this.emit('queue.counts', JSON.stringify({ queue: 'q-cards', waiting: this.waiting }));
    }
  }

  private emit(type: string, data: string): void {
    const event = new MessageEvent<string>(type, { data, lastEventId: String(this.sequence) });
    this.listeners.get(type)?.forEach((listener) => {
      listener(event);
    });
  }
}

export const createFixtureSource: SourceFactory = () => new FixtureEventSource();

/** Fails every open fixture stream. The provider then shows the banner and reconnects with back-off. */
export function dropFixtureStream(): void {
  [...open].forEach((source) => {
    source.fail();
  });
}
