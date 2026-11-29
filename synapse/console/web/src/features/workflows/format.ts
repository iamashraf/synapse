import { formatDateTime } from '@/ui';

/** A studio time in the viewer's zone; text that is not a time is shown as sent. */
export const when = (at: string) => (Number.isNaN(Date.parse(at)) ? at : formatDateTime(at));
export const shortSha = (sha: string) => sha.slice(0, 8);
