import { useContext, useEffect, useRef, useState } from 'react';
import { backoffMs, LiveContext, MAX_ATTEMPTS, type SourceFactory } from './LiveProvider';

/** Events that arrive together ask the screen to read once, not once each. */
export const SIGNAL_MS = 50;
/** Frames that end a feed: `bye` is the server's own max lifetime (reconnect at once), the others are final. */
const FINAL = ['end', 'revoked'] as const;

const browserSource: SourceFactory | undefined = typeof EventSource === 'undefined' ? undefined : (url) => new EventSource(url);

/**
 * Follows one studio event feed (an SSE route that sends ids and state only) so a screen can stop polling.
 * `onSignal` asks the screen to read again through its normal routes: once on open and on every reconnect, and once per burst of
 * `events`. Returns true only while the stream is open and has sent a feed event, so the screen polls until then, and again at
 * once when the stream drops. A failing stream retries with back-off, then stops after MAX_ATTEMPTS; the screen keeps polling,
 * and the feed never throws. Uses the LiveProvider's source factory; without a provider, the browser's EventSource.
 */
export function useFeed(url: string | null, events: readonly string[], onSignal: () => void, random: () => number = Math.random): boolean {
  const context = useContext(LiveContext);
  const create = context === null ? browserSource : context.createSource;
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
    let source: ReturnType<SourceFactory> | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    let attempt = 0;
    let lastId = '';

    const ask = () => {
      clearTimeout(pending);
      pending = setTimeout(() => { signal.current(); }, SIGNAL_MS);
    };
    const drop = (opened: NonNullable<typeof source>) => { opened.close(); setLiveUrl(null); };

    const connect = () => {
      const opened = create(lastId === '' ? url : `${url}?last_event_id=${encodeURIComponent(lastId)}`);
      source = opened;
      opened.addEventListener('open', () => {
        if (stopped || source !== opened) return;
        attempt = 0;
        ask();
      });
      opened.addEventListener('error', () => {
        if (stopped || source !== opened) return;
        drop(opened);
        attempt += 1;
        if (attempt >= MAX_ATTEMPTS) { stopped = true; return; }
        timer = setTimeout(connect, backoffMs(attempt, jitter.current));
      });
      for (const name of names.split(' ')) {
        opened.addEventListener(name, (message) => {
          if (stopped || source !== opened) return;
          if (message.lastEventId) lastId = message.lastEventId;
          setLiveUrl(url);
          ask();
        });
      }
      opened.addEventListener('bye', () => {
        if (stopped || source !== opened) return;
        drop(opened);
        timer = setTimeout(connect, 0);
      });
      for (const name of FINAL) {
        opened.addEventListener(name, () => {
          if (stopped || source !== opened) return;
          stopped = true;
          drop(opened);
        });
      }
    };
    connect();
    return () => {
      stopped = true;
      clearTimeout(timer);
      clearTimeout(pending);
      source?.close();
      setLiveUrl(null);
    };
  }, [url, create, names]);

  return url !== null && liveUrl === url;
}
