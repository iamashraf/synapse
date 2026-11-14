import { Banner } from '@/ui';
import { localClock } from './localTime';
import { useLiveState } from './LiveProvider';

/** The Disconnected state (spec 4.3): shown only while the stream is down and has been up before or is retrying. */
export function LiveBanner() {
  const { status, attempt, lastFreshAt } = useLiveState();
  if (status !== 'reconnecting') return null;
  return (
    <Banner tone="warning" title="Live updates paused.">
      Reconnecting (attempt {attempt}).
      {lastFreshAt !== undefined && <> Showing data from {localClock(lastFreshAt)}.</>}
    </Banner>
  );
}
