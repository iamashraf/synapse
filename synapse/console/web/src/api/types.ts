/**
 * Domain types for the console API. Each one is INFERRED from the validator that checks it at the
 * boundary (schemas.ts), so a type and its runtime check cannot drift apart.
 */
import type { Infer } from './validate';
import type {
  parseCall,
  parseCallList,
  parseMe,
  parseMyStats,
  parseNavEntry,
  parsePresenceAck,
  parseQueueList,
  parseTeam,
} from './schemas';

export type { Infer, Parser } from './validate';

/** Contract v1.2: the role names GET /api/me returns. */
export type Role = Infer<typeof parseMe>['role'];

/**
 * Permission names. The first seven are the slice contract's (v1.2). The rest are routes from spec
 * 4.2 that the slice does not cover: no fixture role holds them, so those screens stay forbidden.
 * The server sends plain strings, so an unknown string is never an error: it just denies.
 */
export type Permission =
  | 'calls.read'
  | 'calls.watch'
  | 'flows.read'
  | 'flows.draft'
  | 'flows.publish'
  | 'lines.read'
  | 'lines.bind'
  | 'review.read'
  | 'answer.read'
  | 'document.approve'
  | 'admin.users.manage'
  | 'admin.erasure.run'
  | 'audit.read';

export type Me = Infer<typeof parseMe>;
export type NavEntry = Infer<typeof parseNavEntry>;
export type MyStats = Infer<typeof parseMyStats>;
export type PresenceAck = Infer<typeof parsePresenceAck>;
export type CallSummary = Infer<typeof parseCall>;
export type CallList = Infer<typeof parseCallList>;
export type QueueList = Infer<typeof parseQueueList>;
export type Team = Infer<typeof parseTeam>;

export type Handler = CallSummary['handler'];
export type Presence = PresenceAck['presence'];
