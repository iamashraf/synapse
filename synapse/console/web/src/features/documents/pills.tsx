import { formatDate, Pill } from '@/ui';
import { messages as m } from './messages';
import type { Audience, DocRow } from './queries';

/** A withdrawn document that a newer edition replaced reads Superseded: it may be kept at a provider to answer questions about the past. A plain withdrawal is erased there. */
export const StatusPill = ({ status, purgedAt, superseded = false }: { readonly status: DocRow['status']; readonly purgedAt?: string | undefined; readonly superseded?: boolean }) =>
  status === 'purged' ? <Pill tone="locked" icon="x">{purgedAt === undefined ? m.status.purged : m.detail.purgedPill(formatDate(purgedAt, { timeZone: 'UTC' }))}</Pill>
    : status === 'approved' ? <Pill tone="verified" icon="check">{m.status.approved}</Pill>
    : status === 'withdrawn' ? <Pill tone="unverified" icon="x">{superseded ? m.status.superseded : m.status.withdrawn}</Pill>
    : <Pill tone="warning" icon="clock">{m.status.draft}</Pill>;

type Sync = DocRow['sync']['state'];
const SYNC_TONE = { synced: 'verified', pending: 'warning', failed: 'danger', read_only: 'unverified' } as const;

/** Where the document stands at the provider. A draft sends nothing. A bank document is sent by a deploy script and not tracked here. */
export function SyncPill({ state, status, builtin = false, superseded = false }: { readonly state: Sync; readonly status: DocRow['status']; readonly builtin?: boolean; readonly superseded?: boolean }) {
  if (state === 'none') return <span className="muted">{builtin ? m.noSyncBank : m.noSync}</span>;
  const words = status === 'withdrawn' || status === 'purged' ? (superseded ? m.sync.pillSuperseded : m.sync.pillWithdrawn) : m.sync.pill;
  return <Pill tone={SYNC_TONE[state]}>{words[state]}</Pill>;
}

export const AudiencePill = ({ audience }: { readonly audience: Audience }) =>
  audience === 'verified' ? <Pill tone="verified" icon="shield-check">{m.audience.verified}</Pill> : <Pill tone="unverified">{m.audience.public}</Pill>;
