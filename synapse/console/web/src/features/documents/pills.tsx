import { Pill } from '@/ui';
import { messages as m } from './messages';
import type { Audience } from './queries';

export const StatusPill = ({ status }: { readonly status: 'draft' | 'approved' | 'withdrawn' }) =>
  status === 'approved' ? <Pill tone="verified" icon="check">{m.status.approved}</Pill>
    : status === 'withdrawn' ? <Pill tone="unverified" icon="x">{m.status.withdrawn}</Pill>
    : <Pill tone="warning" icon="clock">{m.status.draft}</Pill>;

export const AudiencePill = ({ audience }: { readonly audience: Audience }) =>
  audience === 'verified' ? <Pill tone="verified" icon="shield-check">{m.audience.verified}</Pill> : <Pill tone="unverified">{m.audience.public}</Pill>;
