import { Pill } from '@/ui';
import { messages as m } from './messages';
import type { Audience, DocRow } from './queries';

/** A withdrawn document that a newer edition replaced reads Superseded: it may be kept at a provider to answer questions about the past. A plain withdrawal is erased there. */
export const StatusPill = ({ status, supersededBy = null }: { readonly status: 'draft' | 'approved' | 'withdrawn'; readonly supersededBy?: string | null }) =>
  status === 'approved' ? <Pill tone="verified" icon="check">{m.status.approved}</Pill>
    : status === 'withdrawn' ? <Pill tone="unverified" icon="x">{supersededBy === null ? m.status.withdrawn : m.status.superseded}</Pill>
    : <Pill tone="warning" icon="clock">{m.status.draft}</Pill>;

type Sync = DocRow['sync']['state'];
const SYNC_TONE = { synced: 'verified', pending: 'warning', failed: 'danger', read_only: 'unverified' } as const;

/** Where the document stands at the provider. A draft sends nothing. A bank document is sent by a deploy script and not tracked here. */
export function SyncPill({ state, status, builtin = false, superseded = false }: { readonly state: Sync; readonly status: 'draft' | 'approved' | 'withdrawn'; readonly builtin?: boolean; readonly superseded?: boolean }) {
  if (state === 'none') return <span className="muted">{builtin ? m.noSyncBank : m.noSync}</span>;
  const words = status === 'withdrawn' ? (superseded ? m.sync.pillSuperseded : m.sync.pillWithdrawn) : m.sync.pill;
  return <Pill tone={SYNC_TONE[state]}>{words[state]}</Pill>;
}

export const AudiencePill = ({ audience }: { readonly audience: Audience }) =>
  audience === 'verified' ? <Pill tone="verified" icon="shield-check">{m.audience.verified}</Pill> : <Pill tone="unverified">{m.audience.public}</Pill>;
