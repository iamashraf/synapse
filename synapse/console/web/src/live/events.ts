import { literal, num, object, parseCall, ShapeError, str, type Parser } from '@/api';
import type { CallSummary, Presence } from '@/api';

/**
 * Typed live events (spec 5.4). The SSE `event:` name is `type` and the `data:` line is JSON.
 * The id of each event is call-state's sequence number, kept by the provider for reconnects.
 */
export type LiveEvent =
  | { readonly type: 'presence'; readonly userId: string; readonly presence: Presence }
  | { readonly type: 'queue.counts'; readonly queue: string; readonly waiting: number }
  | { readonly type: 'call.upsert'; readonly call: CallSummary }
  | { readonly type: 'call.ended'; readonly callId: string }
  | { readonly type: 'offer'; readonly escalationId: string; readonly callId: string; readonly expiresAt: number }
  | { readonly type: 'banner'; readonly tone: 'info' | 'warning'; readonly message: string }
  /** The server's log no longer holds our last id. Refetch every snapshot query. */
  | { readonly type: 'reset' };

export type LiveEventType = LiveEvent['type'];

const parsers: { readonly [T in LiveEventType]: Parser<Extract<LiveEvent, { type: T }>> } = {
  presence: (value, path) =>
    ({ type: 'presence', ...object({ userId: str, presence: literal('ready', 'not_ready', 'on_call', 'offline') })(value, path) }),
  'queue.counts': (value, path) => ({ type: 'queue.counts', ...object({ queue: str, waiting: num })(value, path) }),
  'call.upsert': (value, path) => ({ type: 'call.upsert', ...object({ call: parseCall })(value, path) }),
  'call.ended': (value, path) => ({ type: 'call.ended', ...object({ callId: str })(value, path) }),
  offer: (value, path) =>
    ({ type: 'offer', ...object({ escalationId: str, callId: str, expiresAt: num })(value, path) }),
  banner: (value, path) =>
    ({ type: 'banner', ...object({ tone: literal('info', 'warning'), message: str })(value, path) }),
  reset: () => ({ type: 'reset' }),
};

export const liveEventTypes = Object.keys(parsers) as readonly LiveEventType[];

function isLiveEventType(name: string): name is LiveEventType {
  return Object.hasOwn(parsers, name);
}

/** Returns the event, or undefined for an unknown name or a bad payload (the stream must not die on one). */
export function parseLiveEvent(name: string, data: string): LiveEvent | undefined {
  if (!isLiveEventType(name)) return undefined;
  try {
    const payload: unknown = data === '' ? {} : JSON.parse(data);
    // `name` is narrowed to the union, so TypeScript cannot pick one parser; each returns its own member.
    return (parsers[name] as Parser<LiveEvent>)(payload);
  } catch (error) {
    if (error instanceof ShapeError || error instanceof SyntaxError) return undefined;
    throw error;
  }
}
