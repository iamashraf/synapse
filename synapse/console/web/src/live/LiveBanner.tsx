import { Banner, Button } from '@/ui';
import { localClock } from './localTime';
import { useLiveRetry, useLiveState } from './LiveProvider';
import { liveMessages } from './messages';

/** The Disconnected state: shown while the stream is down (retrying) or has given up (stopped). */
export function LiveBanner() {
  const { status, attempt, lastFreshAt, reason } = useLiveState();
  const retry = useLiveRetry();
  if (status !== 'reconnecting' && status !== 'stopped') return null;
  const since = lastFreshAt !== undefined && liveMessages.showingFrom(localClock(lastFreshAt));
  if (status === 'stopped') {
    const busy = reason === 'too_many_tabs';
    return (
      <Banner
        tone="warning"
        title={busy ? liveMessages.busyTitle : liveMessages.stoppedTitle}
        action={<Button onClick={retry}>{liveMessages.retry}</Button>}
      >
        {busy ? liveMessages.busyBody : liveMessages.stoppedBody}
        {since}
      </Banner>
    );
  }
  return (
    <Banner tone="warning" title={liveMessages.pausedTitle}>
      {liveMessages.reconnecting(Math.max(attempt, 1))}
      {since}
    </Banner>
  );
}
