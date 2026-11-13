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

/** Spec 1.1 and 4.2. */
export type Role = Infer<typeof parseMe>['roles'][number];

/**
 * Permission names from the spec 7.2 table, plus the route-level ones the shell needs.
 * The server sends plain strings, so an unknown string is never an error: it just denies.
 */
export type Permission =
  | 'agent.presence.set'
  | 'escalation.accept'
  | 'consult.answer'
  | 'call.context'
  | 'call.memory'
  | 'call.action'
  | 'call.control'
  | 'call.wrapup'
  | 'call.view_live'
  | 'call.intervene'
  | 'call.listen'
  | 'call.whisper'
  | 'call.barge'
  | 'call.takeover'
  | 'team.view'
  | 'team.presence.force'
  | 'review.read'
  | 'review.score'
  | 'answer.read'
  | 'answer.verdict'
  | 'document.approve'
  | 'document.reject'
  | 'admin.users.manage'
  | 'admin.routing.edit'
  | 'admin.prompts.request'
  | 'admin.view'
  | 'admin.erasure.run'
  | 'audit.read'
  | 'audit.export';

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
