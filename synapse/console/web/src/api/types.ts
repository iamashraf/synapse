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
  parseHeartbeat,
  parseDeclineAck,
  parseOffer,
  parseOfferList,
  parseApproval,
  parseCorrectionView,
  parseEndAck,
  parseWrapupAck,
  parseTransferOut,
  parseTransferTargets,
  parsePublishResult,
  parseValidation,
  parseCallList,
  parseMe,
  parseNavEntry,
  parsePresenceAck,
} from './schemas';

export type { Infer, JsonValue, Parser } from './validate';
export type { FlowNode };

/** The role names GET /api/me returns. */
export type Role = Infer<typeof parseMe>['role'];

/**
 * Permission names. The server's (routes_table.py ROLE_PERMISSIONS) are canonical: it enforces them, and
 * the web must send and test the same strings. The last four are routes that the gateway
 * does not serve yet: no fixture role holds them, so those screens stay forbidden.
 * The server sends plain strings, so an unknown string is never an error: it just denies.
 */
export const PERMISSIONS = [
  'calls.read',
  'calls.watch',
  'calls.monitor',
  'calls.take_over',
  'cost.read',
  'desk.handle',
  'desk.transfer',
  'flows.read',
  'sim.run',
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
  'answer.review',
  'document.read',
  'document.approve',
  'document.withdraw',
  'erasure.run',
  'audit.read',
  'customers.unlock',
  'tools.read',
  'tools.draft',
  'tools.transition',
  'studio.chat',
  'studio.read',
  'studio.build',
  'studio.promote',
  'studio.disable',
  'studio.stepup',
  'approvals.decide',
  'calls.coach',
  'prompts.read',
  'prompts.feedback',
  'prompts.release',
  'calls.correct',
  'insights.read',
] as const;
export type Permission = (typeof PERMISSIONS)[number];

export interface RetrievalBody {
  readonly top_k: number;
  readonly temperature: number | null;
  readonly top_p: number | null;
  readonly method: 'fused' | 'vector' | 'keyword';
  readonly min_score: number | null;
  readonly chunk_tokens: number;
  readonly chunk_overlap: number;
  readonly embedding: string;
  readonly answer_cache: boolean;
  readonly cache_similarity: number;
}

export type Me = Infer<typeof parseMe>;
export type NavEntry = Infer<typeof parseNavEntry>;
export type PresenceAck = Infer<typeof parsePresenceAck>;
export type CallSummary = Infer<typeof parseCall>;
export type CallDetail = Infer<typeof parseCallDetail>;
export type CallList = Infer<typeof parseCallList>;
export type Health = Infer<typeof parseHealth>;

export type Presence = PresenceAck['presence'];

export type Offer = Infer<typeof parseOffer>;
export type OfferList = Infer<typeof parseOfferList>;
export type Approval = Infer<typeof parseApproval>;
/** The closed reject reasons (synapse/interventions.py REJECT_REASONS): the caller hears a fixed line for each. */
export type RejectReason = 'checks_needed' | 'not_eligible' | 'team_will_call';
/** POST /api/approvals/{rid}/decide. `card` goes only with `edit`, and is one of the approval's `options`. `reason` and `note` go only with `reject`. */
export type DecideBody =
  | { readonly outcome: 'approve'; readonly version: number }
  | { readonly outcome: 'reject'; readonly version: number; readonly reason?: RejectReason; readonly note?: string }
  | { readonly outcome: 'edit'; readonly version: number; readonly card: string };
/** The fixed coach notes (synapse/interventions.py COACH_NOTES). No free text reaches the assistant. */
export type CoachCode = 'apologise_then_answer' | 'calm_and_brief' | 'check_in';
export type AcceptHandoff = Infer<typeof parseAcceptHandoff>;
export type AgentPresenceAck = Infer<typeof parseAgentPresenceAck>;
export type Heartbeat = Infer<typeof parseHeartbeat>;
export type TransferTargets = Infer<typeof parseTransferTargets>;
export type TransferOut = Infer<typeof parseTransferOut>;
export type DeclineAck = Infer<typeof parseDeclineAck>;
export type WrapupAck = Infer<typeof parseWrapupAck>;
export interface SayBody {
  readonly text: string;
}
export interface PageBody {
  readonly page: string;
}
export interface WrapupBody {
  readonly disposition: WrapupAck['disposition'];
}
export type HandBackTopic = 'card_lost' | 'card_freeze' | 'card_replacement' | 'balance' | 'transactions' | 'complaint' | 'other';
export type HandBackMood = 'calm' | 'upset' | 'confused';
/** POST /api/agent/escalations/{eid}/end: the summary the assistant reads next. `done` and `todo` never share a topic. */
export interface HandBackBody {
  readonly disposition: 'resolved' | 'callback_needed' | 'no_answer';
  readonly done: readonly HandBackTopic[];
  readonly todo: readonly HandBackTopic[];
  readonly mood: HandBackMood;
  readonly identity_checked: boolean;
}
export type EndAck = Infer<typeof parseEndAck>;
export type CorrectionView = Infer<typeof parseCorrectionView>;
/** POST /api/calls/{id}/correct. `current` is the card the person saw: a changed one is refused (compare and set). */
export interface CorrectBody {
  readonly field: 'card';
  readonly value: string;
  readonly current: string;
}
export interface TransferBody {
  readonly qid: string;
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
