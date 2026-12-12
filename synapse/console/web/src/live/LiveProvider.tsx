import { useQueryClient } from '@tanstack/react-query';
import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { applyLiveEvent } from './cache';
import { liveEventTypes, parseLiveEvent, type LiveEvent } from './events';

/** The part of EventSource the provider uses. Tests and fixture mode supply their own. */
export interface EventSourceLike {
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void;
  close(): void;
}
export type SourceFactory = (url: string) => EventSourceLike;

const defaultFactory: SourceFactory = (url) => new EventSource(url);

/** HTTP status of a stream request. EventSource hides it, so after a failure one plain request asks; the body is dropped at once. */
export type StatusProbe = (url: string) => Promise<number | undefined>;

const fetchStatus: StatusProbe = (url) => {
  const abort = new AbortController();
  // the body is dropped at once: a 200 would hold a stream slot open
  return fetch(url, { signal: abort.signal }).then((r) => { abort.abort(); return r.status; }, () => undefined);
};

export type LiveStatus =
  /** No stream for this user (auditors and knowledge reviewers), or not signed in. */
  | 'off'
  | 'connecting'
  | 'open'
  | 'reconnecting'
  /** Gave up after MAX_ATTEMPTS failures in a row. The banner offers "Try again". */
  | 'stopped';

export interface LiveState {
  readonly status: LiveStatus;
  /** Failed attempts since the last good connection. */
  readonly attempt: number;
  /** When an event or a connection last arrived (epoch ms). */
  readonly lastFreshAt: number | undefined;
  /** Why the stream stopped early: the server refused it because this sign-in has its most streams open (429). */
  readonly reason?: 'too_many_tabs' | undefined;
}

type Handler = (event: LiveEvent) => void;

interface LiveApi {
  readonly state: LiveState;
  readonly subscribe: (handler: Handler) => () => void;
  /** Restart connecting after the provider has stopped. */
  readonly retry: () => void;
  /** The same factory, for a screen's own per-call stream (callLive.ts). Undefined when this user has no live updates. */
  readonly createSource: SourceFactory | undefined;
  /** The factory for studio event feeds (feed.ts). Always set: a feed needs its own screen's permission, not calls.read. */
  readonly feedSource: SourceFactory;
}

export const LiveContext = createContext<LiveApi | null>(null);

const OFF: LiveState = { status: 'off', attempt: 0, lastFreshAt: undefined };

const BACKOFF_SECONDS = [1, 2, 4, 8, 16, 30] as const;
const JITTER = 0.2;
/** Consecutive failed connections before the provider stops retrying. */
export const MAX_ATTEMPTS = 8;

/** True when what is on screen may be out of date: the stream is retrying or has given up. */
export function isLiveStale(status: LiveStatus): boolean {
  return status === 'reconnecting' || status === 'stopped';
}

/** 1, 2, 4, 8, 16 then 30 seconds, each with up to 20 percent jitter either way. */
export function backoffMs(attempt: number, random: () => number = Math.random): number {
  const index = Math.min(Math.max(attempt, 1), BACKOFF_SECONDS.length) - 1;
  const base = (BACKOFF_SECONDS[index] ?? 30) * 1000;
  return Math.round(base * (1 + (random() * 2 - 1) * JITTER));
}

interface LiveProviderProps {
  /** False for users with no event stream. */
  readonly enabled: boolean;
  readonly url?: string;
  readonly createSource?: SourceFactory;
  readonly now?: () => number;
  readonly random?: () => number;
  /** Defaults to a real request only with the real EventSource. */
  readonly probe?: StatusProbe;
  readonly children: ReactNode;
}

/**
 * One EventSource per tab. It writes events into the Query cache, tracks the last event id, reconnects
 * with back-off, and reports the state so the shell can show the Disconnected banner.
 * A new EventSource cannot send Last-Event-ID itself, so a reconnect carries it as ?last_event_id= (the contract's query form of Last-Event-ID).
 */
export function LiveProvider({
  enabled,
  url = '/api/events',
  createSource = defaultFactory,
  now = Date.now,
  random = Math.random,
  probe = createSource === defaultFactory ? fetchStatus : undefined,
  children,
}: LiveProviderProps) {
  const queryClient = useQueryClient();
  const [state, setState] = useState<LiveState>(OFF);
  const handlers = useRef(new Set<Handler>());
  const restart = useRef<() => void>(() => undefined);

  useEffect(() => {
    if (!enabled) return;
    let source: EventSourceLike | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    let lastEventId: string | undefined;
    let attempt = 0;

    const touch = (patch: Partial<LiveState>) => {
      setState((current) => ({ ...current, ...patch }));
    };

    const connect = (manual = false) => {
      touch({ status: attempt === 0 && !manual ? 'connecting' : 'reconnecting', attempt });
      const target = lastEventId === undefined ? url : `${url}?last_event_id=${encodeURIComponent(lastEventId)}`;
      const opened = createSource(target);
      source = opened;

      opened.addEventListener('open', () => {
        attempt = 0;
        touch({ status: 'open', attempt: 0, lastFreshAt: now() });
      });
      opened.addEventListener('error', () => {
        if (stopped) return;
        opened.close();
        attempt += 1;
        if (attempt >= MAX_ATTEMPTS) {
          touch({ status: 'stopped', attempt });
          return;
        }
        touch({ status: 'reconnecting', attempt });
        timer = setTimeout(connect, backoffMs(attempt, random));
        // Once per failure streak: a refusal for too many tabs will not clear by retrying, so stop and say why.
        if (attempt === 1 && probe) {
          void probe(url).then((status) => {
            if (status !== 429 || stopped || attempt === 0) return; // attempt 0: a later try got through
            clearTimeout(timer);
            source?.close();
            touch({ status: 'stopped', attempt, reason: 'too_many_tabs' });
          });
        }
      });
      for (const type of liveEventTypes) {
        opened.addEventListener(type, (message) => {
          if (message.lastEventId) lastEventId = message.lastEventId;
          const parsed = parseLiveEvent(type, message.data);
          if (!parsed) return;
          // The SSE id tells a repeated line ("yes", "yes" in one second) from one event delivered twice.
          const event: LiveEvent = message.lastEventId && (parsed.type === 'call.transcript' || parsed.type === 'call.transcript_cut') ? { ...parsed, eventId: message.lastEventId } : parsed;
          touch({ lastFreshAt: now() });
          applyLiveEvent(queryClient, event);
          handlers.current.forEach((handler) => {
            handler(event);
          });
        });
      }
    };

    restart.current = () => {
      clearTimeout(timer);
      source?.close();
      attempt = 0;
      touch({ reason: undefined });
      connect(true);
    };
    connect();
    return () => {
      stopped = true;
      clearTimeout(timer);
      source?.close();
    };
  }, [enabled, url, createSource, now, random, probe, queryClient]);

  const api = useMemo<LiveApi>(
    () => ({
      state: enabled ? state : OFF,
      subscribe: (handler) => {
        handlers.current.add(handler);
        return () => {
          handlers.current.delete(handler);
        };
      },
      retry: () => {
        restart.current();
      },
      createSource: enabled ? createSource : undefined,
      feedSource: createSource,
    }),
    [state, enabled, createSource],
  );

  return <LiveContext value={api}>{children}</LiveContext>;
}

function useLiveApi(): LiveApi {
  const api = useContext(LiveContext);
  if (!api) throw new Error('Live hooks need a LiveProvider');
  return api;
}

/** Connection state. Screens disable actions that need fresh data while `status` is "reconnecting". */
export function useLiveState(): LiveState {
  return useLiveApi().state;
}

/** Restart the stream after status "stopped". */
export function useLiveRetry(): () => void {
  return useLiveApi().retry;
}

/** Run `handler` for every live event (offers and banners are not cached, so screens subscribe). */
export function useLiveEvents(handler: Handler): void {
  const { subscribe } = useLiveApi();
  const latest = useRef(handler);
  useEffect(() => {
    latest.current = handler;
  });
  useEffect(
    () =>
      subscribe((event) => {
        latest.current(event);
      }),
    [subscribe],
  );
}
