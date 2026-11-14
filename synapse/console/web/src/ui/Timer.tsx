import { useState, useSyncExternalStore } from 'react';

/** `04:12` under an hour, `1:04:12` over (design language 10.7). */
export function formatDuration(totalSeconds: number): string {
  const seconds = Math.max(0, Math.floor(totalSeconds));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  const two = (n: number) => String(n).padStart(2, '0');
  return h > 0 ? `${String(h)}:${two(m)}:${two(s)}` : `${two(m)}:${two(s)}`;
}

// One 1 s clock for every live Timer: it starts with the first subscriber and stops with the last.
const listeners = new Set<() => void>();
let ticks = 0;
let interval: ReturnType<typeof setInterval> | undefined;

function subscribeClock(listener: () => void): () => void {
  listeners.add(listener);
  interval ??= setInterval(() => {
    ticks += 1;
    listeners.forEach((notify) => { notify(); });
  }, 1000);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && interval !== undefined) {
      clearInterval(interval);
      interval = undefined;
    }
  };
}

const noSubscription = () => () => undefined;
const getTicks = () => ticks;

type TimerProps =
  /** Counts up from an instant (epoch ms). `frozen` holds the shown value, such as while the live stream is down. */
  | { readonly since: number; readonly now?: () => number; readonly frozen?: boolean }
  /** A fixed duration, such as a finished call. */
  | { readonly seconds: number };

function elapsedSeconds(since: number, now: () => number): number {
  return (now() - since) / 1000;
}

function LiveTimer({ since, now, frozen }: { readonly since: number; readonly now: () => number; readonly frozen: boolean }) {
  const tick = useSyncExternalStore(frozen ? noSubscription : subscribeClock, getTicks);
  const [shown, setShown] = useState({ tick, since, seconds: elapsedSeconds(since, now) });
  if (!frozen && (shown.tick !== tick || shown.since !== since)) setShown({ tick, since, seconds: elapsedSeconds(since, now) });
  return <StaticTimer seconds={shown.seconds} />;
}

function StaticTimer({ seconds }: { readonly seconds: number }) {
  const whole = Math.max(0, Math.floor(seconds));
  return (
    <time className="mono" dateTime={`PT${String(whole)}S`}>
      {formatDuration(whole)}
    </time>
  );
}

/** Tabular figures come from the body font settings. Timers are never announced as they tick. */
export function Timer(props: TimerProps) {
  return 'since' in props ? (
    <LiveTimer since={props.since} now={props.now ?? Date.now} frozen={props.frozen ?? false} />
  ) : (
    <StaticTimer seconds={props.seconds} />
  );
}
