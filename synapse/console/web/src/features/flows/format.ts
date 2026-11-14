import type { FlowState, FlowSummary, FlowVersionInfo } from '@/api';
import { formatDateTime, type Tone } from '@/ui';

/** The viewer's local time. Text that is not a date is shown as it came. */
export function formatWhen(iso: string): string {
  return Number.isNaN(new Date(iso).getTime()) ? iso : formatDateTime(iso);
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

export const latestVersion = (flow: FlowSummary): FlowVersionInfo | undefined => newestFirst(flow.versions)[0];
