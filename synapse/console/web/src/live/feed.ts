import { useContext, useEffect, useRef, useState } from 'react';
import { backoffMs, LiveContext, MAX_ATTEMPTS, type EventSourceLike, type SourceFactory } from './LiveProvider';

/** Events that arrive together ask the screen to read once, not once each. */
export const SIGNAL_MS = 50;
/** Frames that end a feed: `bye` is the server's own max lifetime (reconnect at once), the others are final. */
const FINAL = ['end', 'revoked'] as const;

const browserSource: SourceFactory | undefined = typeof EventSource === 'undefined' ? undefined : (url) => new EventSource(url);

interface Sub { readonly signal: () => void; readonly live: (on: boolean) => void }
interface Hub { readonly subs: Set<Sub>; live: boolean; dead: boolean; readonly stop: () => void }

/** One stream per URL and source factory, however many components follow it (the gate report is read by several panels at once). */
const hubs = new WeakMap<SourceFactory, Map<string, Hub>>();

function openHub(create: SourceFactory, url: string, names: readonly string[], jitter: () => number): Hub {
  const hub: Hub = { subs: new Set(), live: false, dead: false, stop: () => { stopped = true; clearTimeout(timer); clearTimeout(pending); source?.close(); } };
  let source: EventSourceLike | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let pending: ReturnType<typeof setTimeout> | undefined;
  let stopped = false;
  let attempt = 0;
  let lastId = '';

  const setLive = (on: boolean) => {
    if (hub.live === on) return;
    hub.live = on;
    hub.subs.forEach((sub) => { sub.live(on); });
  };
  // Every subscriber of one URL reads the same data, so one of them is asked, not all.
  const ask = () => {
    clearTimeout(pending);
    pending = setTimeout(() => { hub.subs.values().next().value?.signal(); }, SIGNAL_MS);
  };
  const drop = (opened: EventSourceLike) => { opened.close(); setLive(false); };
  const end = () => { stopped = true; hub.dead = true; };

  const connect = () => {
    const opened = create(lastId === '' ? url : `${url}?last_event_id=${encodeURIComponent(lastId)}`);
    source = opened;
    const mine = () => !stopped && source === opened;
    opened.addEventListener('open', () => {
      if (!mine()) return;
      attempt = 0;
      ask();
    });
    opened.addEventListener('error', () => {
      if (!mine()) return;
      drop(opened);
      attempt += 1;
      if (attempt >= MAX_ATTEMPTS) { end(); return; }
      timer = setTimeout(connect, backoffMs(attempt, jitter));
    });
    for (const name of names) {
      opened.addEventListener(name, (message) => {
        if (!mine()) return;
        if (message.lastEventId) lastId = message.lastEventId;
        setLive(true);
        ask();
      });
    }
    opened.addEventListener('bye', () => {
      if (!mine()) return;
      drop(opened);
      timer = setTimeout(connect, 0);
    });
    for (const name of FINAL) {
      opened.addEventListener(name, () => {
        if (!mine()) return;
        end();
        drop(opened);
      });
    }
  };
  connect();
  return hub;
}

function join(create: SourceFactory, url: string, names: readonly string[], jitter: () => number, sub: Sub): () => void {
  const byUrl = hubs.get(create) ?? new Map<string, Hub>();
  hubs.set(create, byUrl);
  let hub = byUrl.get(url);
  if (hub === undefined || hub.dead) {
    hub?.stop();
    hub = openHub(create, url, names, jitter);
    byUrl.set(url, hub);
  }
  const mine = hub;
  mine.subs.add(sub);
  if (mine.live) sub.live(true);
  return () => {
    mine.subs.delete(sub);
    if (mine.subs.size === 0) {
      mine.stop();
      if (byUrl.get(url) === mine) byUrl.delete(url);
    }
  };
}

/**
 * Follows one studio event feed (an SSE route that sends ids and state only) so a screen can stop polling.
 * `onSignal` asks the screen to read again through its normal routes: once on open and on every reconnect, and once per burst of
 * `events`. Returns true only while the stream is open and has sent a feed event, so the screen polls until then, and again at
 * once when the stream drops. A failing stream retries with back-off, then stops after MAX_ATTEMPTS; the screen keeps polling,
 * and the feed never throws. Components that follow the same URL share one stream. Uses the LiveProvider's source factory
 * (also for users with no call stream, such as admins); without a provider, the browser's EventSource.
 */
export function useFeed(url: string | null, events: readonly string[], onSignal: () => void, random: () => number = Math.random): boolean {
  const context = useContext(LiveContext);
  const create = context === null ? browserSource : context.feedSource;
  const [liveUrl, setLiveUrl] = useState<string | null>(null);
  const signal = useRef(onSignal);
  const jitter = useRef(random);
  useEffect(() => {
    signal.current = onSignal;
    jitter.current = random;
  });
  const names = events.join(' ');

  useEffect(() => {
    if (url === null || !create) return;
    const leave = join(create, url, names.split(' '), () => jitter.current(), {
      signal: () => { signal.current(); },
      live: (on) => { setLiveUrl(on ? url : null); },
    });
    return () => {
      leave();
      setLiveUrl(null);
    };
  }, [url, create, names]);

  return url !== null && liveUrl === url;
}
