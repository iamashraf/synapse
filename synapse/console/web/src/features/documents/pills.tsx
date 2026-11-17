import { Pill } from '@/ui';
import { messages as m } from './messages';
import type { Audience } from './queries';

export const StatusPill = ({ status }: { readonly status: 'draft' | 'approved' }) =>
  status === 'approved' ? <Pill tone="verified" icon="check">{m.status.approved}</Pill> : <Pill tone="warning" icon="clock">{m.status.draft}</Pill>;

export const AudiencePill = ({ audience }: { readonly audience: Audience }) =>
  audience === 'verified' ? <Pill tone="locked" icon="eye">{m.audience.verified}</Pill> : <Pill tone="unverified">{m.audience.public}</Pill>;
