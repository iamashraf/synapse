/**
 * Domain types for the console API. Each one is INFERRED from the validator that checks it at the
 * boundary (schemas.ts), so a type and its runtime check cannot drift apart.
 */
import type { parseAcceptResult, parseChatMessages, parseChatSession, parseProposals } from './assistantSchemas';
import type { Infer } from './validate';
import type {
  FlowNode,
  parseCall,
  parseCallDetail,
  parseCatalogue,
  parseHealth,
  parseDraftAck,
  parseFlowGraph,
  parseFlowList,
  parseFlowVersion,
  parseIssue,
  parseLine,
  parseLineList,
  parseRetrievalList,
  parseLoginResult,
  parseAcceptHandoff,
  parseAgentPresenceAck,
  parseRestore,
  parseDeclineAck,
  parseOffer,
  parseOfferList,
  parseApproval,
  parseWrapupAck,
  parsePublishResult,
  parseValidation,
  parseCallList,
  parseMe,
  parseMyStats,
  parseNavEntry,
  parsePresenceAck,
  parseQueueList,
  parseTeam,
} from './schemas';

export type { Infer, JsonValue, Parser } from './validate';
export type { FlowNode };

/** Contract v1.2: the role names GET /api/me returns. */
export type Role = Infer<typeof parseMe>['role'];

/**
 * Permission names. The server's (routes_table.py ROLE_PERMISSIONS) are canonical: it enforces them, and
 * the web must send and test the same strings. The last four are routes from spec 4.2 that the gateway
 * does not serve yet: no fixture role holds them, so those screens stay forbidden.
 * The server sends plain strings, so an unknown string is never an error: it just denies.
 */
export const PERMISSIONS = [
  'calls.read',
  'calls.watch',
  'calls.monitor',
  'cost.read',
  'desk.handle',
  'flows.read',
  'flows.draft',
  'flows.publish',
  'lines.read',
  'lines.bind',
  'retrieval.read',
  'retrieval.write',
  'users.read',
  'users.create',
  'users.disable',
  'users.manage',
  'teams.manage',
  'teams.assign',
  'routing.mode',
  'reviews.read',
  'reviews.score',
  'answer.read',
  'document.read',
  'document.approve',
  'erasure.run',
  'audit.read',
  'tools.read',
  'tools.draft',
  'tools.transition',
  'studio.chat',
  'approvals.decide',
  'calls.coach',
] as const;
export type Permission = (typeof PERMISSIONS)[number];

/** PUT /api/retrieval/settings/{scope}: wire names, every value validated by the server. */
export interface RetrievalBody {
  readonly top_k: number;
  readonly temperature: number | null;
  readonly top_p: number | null;
  readonly citation_required: boolean;
}

export type Me = Infer<typeof parseMe>;
export type NavEntry = Infer<typeof parseNavEntry>;
export type MyStats = Infer<typeof parseMyStats>;
export type PresenceAck = Infer<typeof parsePresenceAck>;
export type CallSummary = Infer<typeof parseCall>;
export type CallDetail = Infer<typeof parseCallDetail>;
export type CallList = Infer<typeof parseCallList>;
export type Health = Infer<typeof parseHealth>;
export type QueueList = Infer<typeof parseQueueList>;
export type Team = Infer<typeof parseTeam>;

export type Presence = PresenceAck['presence'];

export type Offer = Infer<typeof parseOffer>;
export type OfferList = Infer<typeof parseOfferList>;
export type Approval = Infer<typeof parseApproval>;
/** POST /api/approvals/{rid}/decide. `card` goes only with `edit`, and is one of the approval's `options`. */
export type DecideBody =
  | { readonly outcome: 'approve' | 'reject'; readonly version: number }
  | { readonly outcome: 'edit'; readonly version: number; readonly card: string };
/** The fixed coach notes (synapse/interventions.py COACH_NOTES). No free text reaches the assistant. */
export type CoachCode = 'apologise_then_answer' | 'calm_and_brief' | 'check_in';
export type AcceptHandoff = Infer<typeof parseAcceptHandoff>;
export type Restore = Infer<typeof parseRestore>;
export type AgentPresenceAck = Infer<typeof parseAgentPresenceAck>;
export type DeclineAck = Infer<typeof parseDeclineAck>;
export type WrapupAck = Infer<typeof parseWrapupAck>;
/** A person's typed turn to the caller. The server cleans and caps it (1000 characters). */
export interface SayBody {
  readonly text: string;
}
export interface WrapupBody {
  readonly disposition: WrapupAck['disposition'];
}

export type LoginResult = Infer<typeof parseLoginResult>;
export type Catalogue = Infer<typeof parseCatalogue>;
export type StepType = Catalogue['stepTypes'][number];
export type StepField = StepType['fields'][number];
export type FlowList = Infer<typeof parseFlowList>;
export type FlowSummary = FlowList['items'][number];
export type FlowVersionInfo = FlowSummary['versions'][number];
export type FlowState = FlowVersionInfo['state'];
export type FlowGraph = Infer<typeof parseFlowGraph>;
export type FlowEdge = FlowGraph['edges'][number];
export type FlowVersion = Infer<typeof parseFlowVersion>;
export type FlowLayout = FlowVersion['layout'];
export type FlowIssue = Infer<typeof parseIssue>;
export type Validation = Infer<typeof parseValidation>;
export type DraftAck = Infer<typeof parseDraftAck>;
export type PublishResult = Infer<typeof parsePublishResult>;
export type Line = Infer<typeof parseLine>;
export type LineList = Infer<typeof parseLineList>;
export type RetrievalItem = Infer<typeof parseRetrievalList>['items'][number];

/** Request bodies. Top-level keys are snake_cased on the way out; graph and layout inner data are sent as they are. */
export interface LoginBody { readonly username: string; readonly password: string }
export interface DraftBody {
  readonly graph: FlowGraph;
  readonly layout?: NonNullable<FlowLayout>;
  readonly base: { readonly version: string; readonly sha256: string } | null;
}
export interface BindBody {
  readonly flow: string;
  readonly version: string;
  readonly expected: { readonly flow: string; readonly version: string };
  /** Absent keeps the number, null removes it. */
  readonly number?: string | null;
}

export type ChatSession = Infer<typeof parseChatSession>;
export type ChatMessages = Infer<typeof parseChatMessages>;
export type ChatMessage = ChatMessages['items'][number];
export type Proposal = Infer<typeof parseProposals>['items'][number];
export type ProposalChange = Proposal['diff']['changes'][number];
export type AcceptResult = Infer<typeof parseAcceptResult>;
export interface ChatMessageBody {
  readonly text: string;
  readonly attachments?: readonly { readonly name: string; readonly text: string }[];
}
export interface AcceptBody {
  readonly change_ids: readonly string[];
  readonly if_match_rev: number;
}
