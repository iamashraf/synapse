import { bool, citedSources, lenientSeq, literal, nullable, num, object, optional, parseCall, seqNum as seq, ShapeError, speaker, str, type Parser } from '@/api';
import type { CallSummary, Presence } from '@/api';

/**
 * Typed live events (spec 5.4). The SSE `event:` name is `type` and the `data:` line is JSON.
 * The id of each event is call-state's sequence number, kept by the provider for reconnects.
 */
export type LiveEvent =
  | { readonly type: 'presence'; readonly userId: string; readonly presence: Presence }
  | { readonly type: 'queue.counts'; readonly queue: string; readonly waiting: number }
  /** Contract v1.3 payloads. Parsers ignore unknown fields. `reason` is `hangup`, `closed` or `expired` (any other string is kept and shows as a plain "Ended"); `reason` and `at` are null when the gateway masked them. */
  | { readonly type: 'call.started'; readonly call: CallSummary }
  | { readonly type: 'call.step'; readonly id: string; readonly step: string | null; readonly event: string | null; readonly at: string | null }
  | { readonly type: 'call.transcript'; readonly id: string; readonly at: string | null; readonly who: 'caller' | 'agent' | 'system' | 'person' | 'other' | null; readonly text: string | null; readonly seq?: number | undefined; readonly final?: boolean | undefined; readonly channel?: string | undefined; readonly truncated?: boolean | undefined; readonly sources?: ReturnType<typeof citedSources>; readonly eventId?: string }
  /** Contract v1.6j: the caller interrupted this speaker; the transcript line with this seq is cut off. */
  | { readonly type: 'call.transcript_cut'; readonly id: string; readonly at: string | null; readonly who: 'caller' | 'agent' | 'system' | 'person' | 'other'; readonly seq: number; readonly eventId?: string }
  | { readonly type: 'call.ended'; readonly id: string; readonly at: string | null; readonly reason: string | null }
  | { readonly type: 'flow.published'; readonly flow: string; readonly version: string; readonly sha256: string }
  | { readonly type: 'line.bound'; readonly line: string; readonly flow: string; readonly version: string }
  | { readonly type: 'offer'; readonly escalationId: string; readonly callId: string; readonly expiresAt: number; readonly kind?: 'voice' | 'chat' | undefined }
  | { readonly type: 'banner'; readonly tone: 'info' | 'warning'; readonly message: string }
  /** Supervisor alerts. Only the id travels: the screen asks GET /api/alerts again, so what it shows is always the gateway's masked list. */
  | { readonly type: 'alert.raised'; readonly id: string }
  | { readonly type: 'alert.cleared'; readonly id: string }
  /** The server's log no longer holds our last id. Refetch every snapshot query. */
  | { readonly type: 'reset' };

export type LiveEventType = LiveEvent['type'];

const parsers: { readonly [T in LiveEventType]: Parser<Extract<LiveEvent, { type: T }>> } = {
  presence: (value, path) =>
    ({ type: 'presence', ...object({ userId: str, presence: literal('ready', 'not_ready', 'on_call', 'offline') })(value, path) }),
  'queue.counts': (value, path) => ({ type: 'queue.counts', ...object({ queue: str, waiting: num })(value, path) }),
  'call.started': (value, path) => ({ type: 'call.started', call: parseCall(value, path) }),
  'call.step': (value, path) => ({ type: 'call.step', ...object({ id: str, step: nullable(str), event: nullable(str), at: nullable(str) })(value, path) }),
  'call.transcript': (value, path) =>
    ({ type: 'call.transcript', ...object({ id: str, at: nullable(str), who: nullable(speaker), text: nullable(str), seq: lenientSeq, final: optional(bool), channel: optional(str), truncated: optional(bool), sources: citedSources })(value, path) }),
  'call.transcript_cut': (value, path) =>
    ({ type: 'call.transcript_cut', ...object({ id: str, at: nullable(str), who: speaker, seq })(value, path) }),
  'call.ended': (value, path) => ({ type: 'call.ended', ...object({ id: str, at: nullable(str), reason: nullable(str) })(value, path) }),
  'flow.published': (value, path) => ({ type: 'flow.published', ...object({ flow: str, version: str, sha256: str })(value, path) }),
  'line.bound': (value, path) => ({ type: 'line.bound', ...object({ line: str, flow: str, version: str })(value, path) }),
  offer: (value, path) =>
    ({ type: 'offer', ...object({ escalationId: str, callId: str, expiresAt: num, kind: optional(literal('voice', 'chat')) })(value, path) }),
  banner: (value, path) =>
    ({ type: 'banner', ...object({ tone: literal('info', 'warning'), message: str })(value, path) }),
  'alert.raised': (value, path) => ({ type: 'alert.raised', ...object({ id: str })(value, path) }),
  'alert.cleared': (value, path) => ({ type: 'alert.cleared', ...object({ id: str })(value, path) }),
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
