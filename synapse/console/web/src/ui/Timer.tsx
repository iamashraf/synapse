import { useEffect, useState } from 'react';

/** `04:12` under an hour, `1:04:12` over (design language 10.7). */
export function formatDuration(totalSeconds: number): string {
  const seconds = Math.max(0, Math.floor(totalSeconds));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  const two = (n: number) => String(n).padStart(2, '0');
  return h > 0 ? `${String(h)}:${two(m)}:${two(s)}` : `${two(m)}:${two(s)}`;
}

type TimerProps =
  /** Counts up from an instant (epoch ms). */
  | { readonly since: number; readonly now?: () => number }
  /** A fixed duration, such as a finished call. */
  | { readonly seconds: number };

function elapsedSeconds(since: number, now: () => number): number {
  return (now() - since) / 1000;
}

function LiveTimer({ since, now }: { readonly since: number; readonly now: () => number }) {
  const [seconds, setSeconds] = useState(() => elapsedSeconds(since, now));
  useEffect(() => {
    const id = setInterval(() => {
      setSeconds(elapsedSeconds(since, now));
    }, 1000);
    return () => {
      clearInterval(id);
    };
  }, [since, now]);
  return <StaticTimer seconds={seconds} />;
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
    <LiveTimer since={props.since} now={props.now ?? Date.now} />
  ) : (
    <StaticTimer seconds={props.seconds} />
  );
}
