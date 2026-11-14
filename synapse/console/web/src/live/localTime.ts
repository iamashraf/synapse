import { formatClock } from '@/ui';

/** hh:mm:ss in the viewer's own time zone, 24 hour. */
export const localClock = (epochMs: number): string => formatClock(epochMs);
