import type { FlowState, FlowSummary, FlowVersionInfo } from '@/api';
import type { Tone } from '@/ui';

const when = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' });

/** UTC, so two staff in two time zones read the same time. */
export function formatWhen(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : when.format(date);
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
