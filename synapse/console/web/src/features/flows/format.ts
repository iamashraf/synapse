import type { FlowState, FlowSummary, FlowVersionInfo } from '@/api';
import { formatDate, formatDateTime, formatDurationWords, timeMs, type Tone } from '@/ui';
import { messages } from './messages';

/** The viewer's local time. Text that is not a date is shown as it came. */
export function formatWhen(iso: string): string {
  return Number.isNaN(new Date(iso).getTime()) ? iso : formatDateTime(iso);
}

/** "2 min ago" for the first day, then the date. Text that is not a date is shown as it came. */
export function savedWhen(iso: string, now: number = Date.now()): string {
  const at = timeMs(iso);
  if (at === null) return iso;
  const seconds = (now - at) / 1000;
  return seconds < 86400 ? messages.editor.bar.ago(formatDurationWords(seconds)) : formatDate(at);
}

export const shortSha = (sha: string): string => sha.slice(0, 8);

export const stateTone: Readonly<Record<FlowState, Tone>> = {
  active: 'verified',
  candidate: 'unverified',
  retired: 'locked',
  rejected: 'danger',
};

/** Newest first. Version names are v001, v002, so a numeric compare is right. */
export function newestFirst(versions: readonly FlowVersionInfo[]): FlowVersionInfo[] {
  return [...versions].sort((a, b) => b.version.localeCompare(a.version, 'en', { numeric: true }));
}

/** The name a save on top of `version` will get: the same prefix and padding, one more (v004 becomes v005). */
export const nextVersion = (version: string): string => version.replace(/\d+$/, (n) => String(Number(n) + 1).padStart(n.length, '0'));

export const latestVersion = (flow: FlowSummary): FlowVersionInfo | undefined => newestFirst(flow.versions)[0];
