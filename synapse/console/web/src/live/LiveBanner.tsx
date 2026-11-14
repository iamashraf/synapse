import { Banner, Button } from '@/ui';
import { localClock } from './localTime';
import { useLiveRetry, useLiveState } from './LiveProvider';
import { liveMessages } from './messages';

/** The Disconnected state (spec 4.3): shown while the stream is down (retrying) or has given up (stopped). */
export function LiveBanner() {
  const { status, attempt, lastFreshAt } = useLiveState();
  const retry = useLiveRetry();
  if (status !== 'reconnecting' && status !== 'stopped') return null;
  const since = lastFreshAt !== undefined && <> Showing data from {localClock(lastFreshAt)}.</>;
  if (status === 'stopped') {
    return (
      <Banner
        tone="warning"
        title={liveMessages.stoppedTitle}
        action={<Button onClick={retry}>{liveMessages.retry}</Button>}
      >
        {liveMessages.stoppedBody}
        {since}
      </Banner>
    );
  }
  return (
    <Banner tone="warning" title={liveMessages.pausedTitle}>
      Reconnecting (attempt {Math.max(attempt, 1)}).
      {since}
    </Banner>
  );
}
