import { useContext, useEffect, useReducer } from 'react';
import { arrayOf, bool, citedSources, lenientSeq, literal, nullable, num, object, optional, seqNum, ShapeError, speaker, str, type Parser } from '@/api';
import { backoffMs, LiveContext, MAX_ATTEMPTS } from './LiveProvider';

/**
 * One call's live transcript: GET /api/calls/{id}/live. Its own stream, apart from the firehose, so partials and
 * speaking frames never reach the wall. The first frame of every (re)connect is a snapshot that replaces all state.
 */
type Who = 'caller' | 'agent' | 'person';
const who: Parser<Who> = literal('caller', 'agent', 'person');

export interface LiveTurn {
  readonly at: string | null;
  readonly who: 'caller' | 'agent' | 'system' | 'person' | 'other' | null;
  readonly text: string | null;
  readonly seq?: number | undefined;
  readonly seg?: string | undefined;
  readonly truncated?: boolean | undefined;
  readonly sources?: ReturnType<typeof citedSources>;
  readonly person?: string | null | undefined;
}
/** A line still being spoken, already masked by the server. `updatedAt` is epoch ms, for the 10 s orphan rule. */
export interface LivePartial { readonly who: Who; readonly seg: string; readonly rev: number; readonly text: string; readonly held: boolean; readonly updatedAt: number }
export type CallLiveStatus = 'off' | 'connecting' | 'open' | 'reconnecting' | 'stopped' | 'revoked' | 'ended';

export interface CallLiveState {
  readonly status: CallLiveStatus;
  /** Undefined until the first snapshot: until then the screen shows the transcript it read over REST. */
  readonly turns: readonly LiveTurn[] | undefined;
  readonly partials: readonly LivePartial[];
  readonly speaking: Readonly<Partial<Record<Who, boolean | undefined>>>;
}

const turn = object({ at: nullable(str), who: nullable(speaker), text: nullable(str), seq: lenientSeq, seg: optional(str), truncated: optional(bool), final: optional(bool), sources: citedSources, person: optional(nullable(str)) });
const partial = object({ who, seg: str, rev: num, text: str, held: bool });

type Frame =
  | { readonly type: 'snapshot'; readonly transcript: readonly (LiveTurn & { final?: boolean | undefined })[]; readonly partials: readonly Omit<LivePartial, 'updatedAt'>[]; readonly speaking: CallLiveState['speaking'] }
  | ({ readonly type: 'call.transcript' } & LiveTurn & { readonly final?: boolean | undefined })
  | { readonly type: 'call.transcript_cut'; readonly who: Who; readonly seq: number }
  | ({ readonly type: 'call.transcript_partial' } & Omit<LivePartial, 'updatedAt'>)
  | { readonly type: 'call.speaking'; readonly who: Who; readonly on: boolean }
  | { readonly type: 'call.ended' }
  | { readonly type: 'revoked' }
  | { readonly type: 'reset' };

const parsers: Readonly<Record<Frame['type'], Parser<Frame>>> = {
  snapshot: (value, path) => ({
    type: 'snapshot',
    ...object({ transcript: arrayOf(turn), partials: arrayOf(partial), speaking: object({ caller: optional(bool), agent: optional(bool), person: optional(bool) }) })(value, path),
  }),
  'call.transcript': (value, path) => ({ type: 'call.transcript', ...turn(value, path) }),
  'call.transcript_cut': (value, path) => ({ type: 'call.transcript_cut', ...object({ who, seq: seqNum })(value, path) }),
  'call.transcript_partial': (value, path) => ({ type: 'call.transcript_partial', ...partial(value, path) }),
  'call.speaking': (value, path) => ({ type: 'call.speaking', ...object({ who, on: bool })(value, path) }),
  'call.ended': () => ({ type: 'call.ended' }),
  revoked: () => ({ type: 'revoked' }),
  reset: () => ({ type: 'reset' }),
};
export const callLiveFrames = Object.keys(parsers) as readonly Frame['type'][];

/** The frame, or undefined for a bad payload (one bad frame must not end the stream). */
export function parseCallLiveFrame(name: string, data: string): Frame | undefined {
  const parse = Object.hasOwn(parsers, name) ? parsers[name as Frame['type']] : undefined;
  if (!parse) return undefined;
  try {
    return parse(data === '' ? {} : JSON.parse(data));
  } catch (error) {
    if (error instanceof ShapeError || error instanceof SyntaxError) return undefined;
    throw error;
  }
}

export type CallLiveAction = Frame | { readonly type: 'status'; readonly status: CallLiveStatus } | { readonly type: 'tick' } | { readonly type: 'clear' };
/** Speaking is off and no update for this long: the partial is an orphan whose final never came. */
export const ORPHAN_MS = 10_000;
export const initialCallLive: CallLiveState = { status: 'off', turns: undefined, partials: [], speaking: {} };

const sameLine = (a: LiveTurn, b: LiveTurn) => (a.seq !== undefined && b.seq !== undefined ? a.seq === b.seq && a.who === b.who : a.at === b.at && a.who === b.who && a.text === b.text);

/** Pure, so the client rules are tested without a stream. `now` is epoch ms. */
export function reduceCallLive(state: CallLiveState, action: CallLiveAction, now: number = Date.now()): CallLiveState {
  switch (action.type) {
    case 'status':
      // Given up: the screen goes back to its REST transcript, which the firehose or a poll keeps current.
      return action.status === 'stopped' ? { ...initialCallLive, status: 'stopped' } : { ...state, status: action.status };
    case 'clear':
      return initialCallLive;
    case 'snapshot': {
      const turns = action.transcript.filter((t) => t.final !== false).map(({ final: _final, ...t }) => t);
      const finalSegs = new Set(turns.flatMap((t) => (t.seg === undefined ? [] : [t.seg])));
      const partials = action.partials.filter((p) => !finalSegs.has(p.seg)).map((p) => ({ ...p, updatedAt: now }));
      return { ...state, turns, partials, speaking: action.speaking };
    }
    case 'revoked':
      return { status: 'revoked', turns: [], partials: [], speaking: {} };
    case 'call.ended':
      return { ...state, status: 'ended', partials: [], speaking: {} };
    case 'tick': {
      const partials = state.partials.filter((p) => state.speaking[p.who] === true || now - p.updatedAt < ORPHAN_MS);
      return partials.length === state.partials.length ? state : { ...state, partials };
    }
    case 'reset':
      return state;
  }
  if (state.turns === undefined) return state; // the server always sends a snapshot first: anything before it is not ours
  const { turns } = state;
  switch (action.type) {
    case 'call.transcript': {
      if (action.final === false) return state; // partials stand for interim text now
      const { type: _type, final: _final, ...line } = action;
      const partials = line.seg === undefined ? state.partials : state.partials.filter((p) => p.seg !== line.seg);
      if (turns.some((t) => sameLine(t, line))) return partials === state.partials ? state : { ...state, partials };
      return { ...state, turns: [...turns, line], partials }; // one state change: the partial goes as its final lands
    }
    case 'call.transcript_cut': {
      const index = turns.findLastIndex((t) => t.seq === action.seq && t.who === action.who);
      if (index < 0 || turns[index]?.truncated === true) return state;
      return { ...state, turns: turns.map((t, i) => (i === index ? { ...t, truncated: true } : t)) };
    }
    case 'call.transcript_partial': {
      const { type: _type, ...next } = action;
      if (turns.some((t) => t.seg === next.seg)) return state; // already final
      const old = state.partials.find((p) => p.who === next.who);
      if (old?.seg === next.seg && next.rev <= old.rev) return state;
      const fresh = { ...next, updatedAt: now };
      // Replace whole, never append; the row keeps its place.
      return { ...state, partials: old ? state.partials.map((p) => (p === old ? fresh : p)) : [...state.partials, fresh] };
    }
    case 'call.speaking':
      return { ...state, speaking: { ...state.speaking, [action.who]: action.on } };
  }
}

/** True while the screen shows lines that may be behind: the stream is retrying or gave up. */
export const isCallLiveStale = (state: CallLiveState): boolean => state.turns !== undefined && (state.status === 'reconnecting' || state.status === 'stopped');

/**
 * Follows one call while `enabled`. Uses the LiveProvider's source factory (tests and fixture mode pass their own); with no
 * provider it never connects. EventSource cannot see the HTTP status, so a 403, 404, 429 or 503 is retried with the same back-off
 * as the firehose and then stops; the screen keeps its REST transcript meanwhile. `call.ended` and `revoked` close for good.
 */
export function useCallLive(callId: string, enabled: boolean, random: () => number = Math.random): CallLiveState {
  const createSource = useContext(LiveContext)?.createSource;
  const [state, dispatch] = useReducer((s: CallLiveState, a: CallLiveAction) => reduceCallLive(s, a), initialCallLive);

  useEffect(() => {
    dispatch({ type: 'clear' }); // another call, or the stream turned off: nothing of the last one stays
    if (!enabled || !createSource) return;
    let source: ReturnType<typeof createSource> | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let done = false;
    let attempt = 0;
    const url = `/api/calls/${encodeURIComponent(callId)}/live`;
    const finish = () => { done = true; clearTimeout(timer); source?.close(); };

    const connect = () => {
      dispatch({ type: 'status', status: attempt === 0 ? 'connecting' : 'reconnecting' });
      const opened = createSource(url);
      source = opened;
      opened.addEventListener('open', () => { attempt = 0; dispatch({ type: 'status', status: 'open' }); });
      opened.addEventListener('error', () => {
        if (done) return;
        opened.close();
        attempt += 1;
        if (attempt >= MAX_ATTEMPTS) { dispatch({ type: 'status', status: 'stopped' }); return; }
        dispatch({ type: 'status', status: 'reconnecting' });
        timer = setTimeout(connect, backoffMs(attempt, random));
      });
      for (const name of callLiveFrames) {
        opened.addEventListener(name, (message) => {
          if (done) return;
          const frame = parseCallLiveFrame(name, message.data);
          if (!frame) return;
          if (frame.type === 'reset') { // reconnect: the server sends a new snapshot; back off so a server that keeps resetting is not hammered
            opened.close();
            attempt += 1;
            if (attempt >= MAX_ATTEMPTS) { dispatch({ type: 'status', status: 'stopped' }); return; }
            dispatch({ type: 'status', status: 'reconnecting' });
            timer = setTimeout(connect, backoffMs(attempt, random));
            return;
          }
          dispatch(frame);
          if (frame.type === 'call.ended' || frame.type === 'revoked') finish();
        });
      }
    };
    connect();
    return finish;
  }, [callId, enabled, createSource, random]);

  // The 10 s orphan rule needs a clock only while a partial is shown.
  const hasPartials = state.partials.length > 0;
  useEffect(() => {
    if (!hasPartials) return;
    const clock = setInterval(() => { dispatch({ type: 'tick' }); }, 1000);
    return () => { clearInterval(clock); };
  }, [hasPartials]);

  return state;
}
