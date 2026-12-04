import {
  parseAcceptHandoff, parseAgentPresenceAck, parseApproval, parseApprovalList, parseCorrectAck, parseCorrectionView, parseHeartbeat, parseAside, parseDecideAck, parseMonitorStart, parseDeclineAck, parseEndAck, parseOfferList, parseRestore, parseSayAck, parseWrapupAck, parseTransferOut, parseTransferTargets,
  parseCallDetail, parseCallList, parseCatalogue, parseDraftAck, parseFlowList, parseHealth, parseFlowVersion, parseLine, parseLineList, parseShadowedLines,
  parseLoginResult, parseMe, parseRetrievalList, parseRetrievalSaved, parsePresenceAck, parsePublishResult, parseValidation,
} from './schemas';
import {
  parseAcceptResult, parseChatMessages, parseChatSession, parseMessageAck, parseProposals, parseTranscript, parseDraft, parseDraftSaved, parseBlocks, parseSubmitResult, parseFlowVersionGraph,
} from './assistantSchemas';
import type { RetrievalBody } from './types';
import type { AcceptBody, AgentPresenceAck, CoachCode, CorrectBody, DecideBody, HandBackBody, PageBody, SayBody, TransferBody, WrapupBody, BindBody, ChatMessageBody, DraftBody, FlowGraph, LoginBody, PresenceAck } from './types';
import { nothing, type Parser } from './validate';

export type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

type Names<P extends string> = P extends `${string}{${infer N}}${infer Rest}` ? N | Names<Rest> : never;

/** `PathParams<'/api/calls/{cid}'>` is `{ cid: string }`. */
export type PathParams<P extends string> = Readonly<Record<Names<P>, string>>;

/** One typed route: its method, path template, response parser and (as a phantom type) its body. */
export interface Endpoint<P extends string, Body, Response> {
  readonly key: string;
  readonly method: Method;
  readonly path: P;
  readonly parse: Parser<Response>;
  /** A fixed query string, such as `state=live`. */
  readonly search?: string;
  /** Type only. Never set at run time. */
  readonly bodyType?: Body;
}

function endpoint<P extends string, Response, Body = never>(
  key: string,
  method: Method,
  path: P,
  parse: Parser<Response>,
  search?: string,
): Endpoint<P, Body, Response> {
  return { key, method, path, parse, ...(search === undefined ? {} : { search }) };
}

/**
 * Modelled endpoints: the ones with a response parser. Add yours here, next to its parser in
 * schemas.ts, and make sure its method and path are in `routeCatalogue` (contract) or `foundationRoutes` below.
 */
export const endpoints = {
  login: endpoint<'/api/login', ReturnType<typeof parseLoginResult>, LoginBody>('login', 'POST', '/api/login', parseLoginResult),
  logout: endpoint('logout', 'POST', '/api/logout', nothing),
  me: endpoint('me', 'GET', '/api/me', parseMe),
  setMyPresence: endpoint<'/api/me/presence', PresenceAck, { readonly presence: 'ready' | 'not_ready' }>(
    'setMyPresence',
    'PUT',
    '/api/me/presence',
    parsePresenceAck,
  ),
  calls: endpoint('calls', 'GET', '/api/calls', parseCallList, 'state=live'),
  call: endpoint('call', 'GET', '/api/calls/{id}', parseCallDetail),
  health: endpoint('health', 'GET', '/api/health', parseHealth),
  catalogue: endpoint('catalogue', 'GET', '/api/catalogue', parseCatalogue),
  flows: endpoint('flows', 'GET', '/api/flows', parseFlowList),
  flowVersion: endpoint('flowVersion', 'GET', '/api/flows/{name}/versions/{version}', parseFlowVersion),
  validateFlow: endpoint<'/api/flows/validate', ReturnType<typeof parseValidation>, { readonly graph: FlowGraph }>(
    'validateFlow', 'POST', '/api/flows/validate', parseValidation,
  ),
  createDraft: endpoint<'/api/flows/{name}/drafts', ReturnType<typeof parseDraftAck>, DraftBody>(
    'createDraft', 'POST', '/api/flows/{name}/drafts', parseDraftAck,
  ),
  publishVersion: endpoint<'/api/flows/{name}/versions/{version}/publish', ReturnType<typeof parsePublishResult>, { readonly sha256: string }>(
    'publishVersion', 'POST', '/api/flows/{name}/versions/{version}/publish', parsePublishResult,
  ),
  rejectVersion: endpoint<'/api/flows/{name}/versions/{version}/reject', undefined, { readonly reason: string }>(
    'rejectVersion', 'POST', '/api/flows/{name}/versions/{version}/reject', nothing,
  ),
  assistantTranscribe: endpoint<'/api/studio/chat/transcribe', ReturnType<typeof parseTranscript>, { readonly audio: string }>(
    'assistantTranscribe', 'POST', '/api/studio/chat/transcribe', parseTranscript,
  ),
  assistantDraft: endpoint('assistantDraft', 'GET', '/api/studio/drafts/{kind}/{name}', parseDraft),
  assistantDraftSubmit: endpoint<'/api/studio/drafts/{kind}/{name}/submit', ReturnType<typeof parseSubmitResult>, { readonly expected_rev: number }>(
    'assistantDraftSubmit', 'POST', '/api/studio/drafts/{kind}/{name}/submit', parseSubmitResult,
  ),
  // The combined builder and flow workspace (a studio flow draft as a graph, saved with If-Match: rev).
  studioDraftSave: endpoint<'/api/studio/drafts/flow/{name}', ReturnType<typeof parseDraftSaved>, { readonly graph: FlowGraph }>(
    'studioDraftSave', 'PUT', '/api/studio/drafts/flow/{name}', parseDraftSaved,
  ),
  studioFlowCatalogue: endpoint('studioFlowCatalogue', 'GET', '/api/studio/flow-catalogue', parseCatalogue),
  studioFlowCheck: endpoint<'/api/studio/flow-check', ReturnType<typeof parseValidation>, { readonly graph: FlowGraph }>(
    'studioFlowCheck', 'POST', '/api/studio/flow-check', parseValidation,
  ),
  /** A flow's version as a graph, for the live version a flow without a draft opens on. */
  studioFlowVersion: endpoint('studioFlowVersion', 'GET', '/api/studio/blocks/flow/{name}/versions/{version}', parseFlowVersionGraph),
  // One page of up to 100 blocks; the workspace follows the cursor (workspace/allBlocks.ts).
  studioBlocks: endpoint('studioBlocks', 'GET', '/api/studio/blocks', parseBlocks, 'limit=100'),
  assistantSessionCreate: endpoint('assistantSessionCreate', 'POST', '/api/studio/chat/sessions', parseChatSession),
  assistantSessionEnd: endpoint('assistantSessionEnd', 'DELETE', '/api/studio/chat/sessions/{s}', parseChatSession),
  assistantMessagePost: endpoint<'/api/studio/chat/sessions/{s}/messages', ReturnType<typeof parseMessageAck>, ChatMessageBody>(
    'assistantMessagePost', 'POST', '/api/studio/chat/sessions/{s}/messages', parseMessageAck,
  ),
  // The first page only: the client has no per-call query string, so there is no cursor (see the report).
  assistantMessages: endpoint('assistantMessages', 'GET', '/api/studio/chat/sessions/{s}/messages', parseChatMessages, 'limit=100'),
  assistantProposals: endpoint('assistantProposals', 'GET', '/api/studio/chat/sessions/{s}/proposals', parseProposals),
  assistantAccept: endpoint<'/api/studio/chat/sessions/{s}/proposals/{p}/accept', ReturnType<typeof parseAcceptResult>, AcceptBody>(
    'assistantAccept', 'POST', '/api/studio/chat/sessions/{s}/proposals/{p}/accept', parseAcceptResult,
  ),
  lines: endpoint('lines', 'GET', '/api/lines', parseLineList),
  shadowedLines: endpoint('shadowedLines', 'GET', '/api/lines/shadowed', parseShadowedLines),
  bindLine: endpoint<'/api/lines/{id}/bind', ReturnType<typeof parseLine>, BindBody>('bindLine', 'POST', '/api/lines/{id}/bind', parseLine),
  retrieval: endpoint('retrieval', 'GET', '/api/retrieval/settings', parseRetrievalList),
  saveRetrieval: endpoint<'/api/retrieval/settings/{scope}', ReturnType<typeof parseRetrievalSaved>, RetrievalBody>(
    'saveRetrieval', 'PUT', '/api/retrieval/settings/{scope}', parseRetrievalSaved,
  ),
  agentPresence: endpoint<'/api/agent/presence', AgentPresenceAck, { readonly state: AgentPresenceAck['state']; readonly reason?: string }>(
    'agentPresence', 'PUT', '/api/agent/presence', parseAgentPresenceAck,
  ),
  agentHeartbeat: endpoint<'/api/agent/heartbeat', ReturnType<typeof parseHeartbeat>, PageBody>('agentHeartbeat', 'POST', '/api/agent/heartbeat', parseHeartbeat),
  agentLeaving: endpoint<'/api/agent/leaving', ReturnType<typeof parseSayAck>, PageBody>('agentLeaving', 'POST', '/api/agent/leaving', parseSayAck),
  agentOffers: endpoint('agentOffers', 'GET', '/api/agent/escalations/offers', parseOfferList),
  agentMine: endpoint('agentMine', 'GET', '/api/agent/escalations/mine', parseRestore),
  agentAccept: endpoint('agentAccept', 'POST', '/api/agent/escalations/{eid}/accept', parseAcceptHandoff),
  agentDecline: endpoint('agentDecline', 'POST', '/api/agent/escalations/{eid}/decline', parseDeclineAck),
  agentSay: endpoint<'/api/agent/escalations/{eid}/say', ReturnType<typeof parseSayAck>, SayBody>(
    'agentSay', 'POST', '/api/agent/escalations/{eid}/say', parseSayAck,
  ),
  agentAside: endpoint('agentAside', 'GET', '/api/agent/aside', parseAside),
  monitorStart: endpoint<'/api/calls/{id}/monitor', ReturnType<typeof parseMonitorStart>, { readonly mode: 'listen' | 'whisper' }>(
    'monitorStart', 'POST', '/api/calls/{id}/monitor', parseMonitorStart,
  ),
  monitorStop: endpoint('monitorStop', 'DELETE', '/api/calls/{id}/monitor', nothing),
  monitorRenew: endpoint('monitorRenew', 'POST', '/api/calls/{id}/monitor/renew', nothing),
  takeOver: endpoint('takeOver', 'POST', '/api/calls/{id}/take-over', parseAcceptHandoff),
  agentEnd: endpoint<'/api/agent/escalations/{eid}/end', ReturnType<typeof parseEndAck>, HandBackBody | undefined>('agentEnd', 'POST', '/api/agent/escalations/{eid}/end', parseEndAck),
  agentEndCall: endpoint('agentEndCall', 'POST', '/api/agent/escalations/{eid}/end-call', parseEndAck),
  agentTransferTargets: endpoint('agentTransferTargets', 'GET', '/api/agent/escalations/{eid}/transfer-targets', parseTransferTargets),
  agentTransfer: endpoint<'/api/agent/escalations/{eid}/transfer', ReturnType<typeof parseTransferOut>, TransferBody>(
    'agentTransfer', 'POST', '/api/agent/escalations/{eid}/transfer', parseTransferOut,
  ),
  agentWrapup: endpoint<'/api/agent/wrapup', ReturnType<typeof parseWrapupAck>, WrapupBody>('agentWrapup', 'POST', '/api/agent/wrapup', parseWrapupAck),
  approvals: endpoint('approvals', 'GET', '/api/approvals', parseApprovalList),
  approvalClaim: endpoint<'/api/approvals/{rid}/claim', ReturnType<typeof parseApproval>, { readonly version: number }>(
    'approvalClaim', 'POST', '/api/approvals/{rid}/claim', parseApproval,
  ),
  approvalDecide: endpoint<'/api/approvals/{rid}/decide', ReturnType<typeof parseDecideAck>, DecideBody>(
    'approvalDecide', 'POST', '/api/approvals/{rid}/decide', parseDecideAck,
  ),
  coachCall: endpoint<'/api/calls/{id}/coach', undefined, { readonly code: CoachCode }>('coachCall', 'POST', '/api/calls/{id}/coach', nothing),
  callCorrection: endpoint('callCorrection', 'GET', '/api/calls/{id}/correction', parseCorrectionView),
  callCorrect: endpoint<'/api/calls/{id}/correct', ReturnType<typeof parseCorrectAck>, CorrectBody>('callCorrect', 'POST', '/api/calls/{id}/correct', parseCorrectAck),
} as const;

export interface Route {
  readonly method: Method;
  readonly path: string;
}

const contractRoute = (method: Method, path: string): Route => ({ method, path });

/**
 * Exactly the routes of the slice contract (slice-api-contract.md v1.2). A test pins this list.
 * A route here without an entry in `endpoints` has no response model yet.
 */
export const routeCatalogue: readonly Route[] = [
  contractRoute('POST', '/api/login'),
  contractRoute('POST', '/api/logout'),
  contractRoute('GET', '/api/me'),
  contractRoute('GET', '/api/catalogue'),
  contractRoute('GET', '/api/flows'),
  contractRoute('GET', '/api/flows/{name}/versions/{version}'),
  contractRoute('POST', '/api/flows/validate'),
  contractRoute('POST', '/api/flows/{name}/drafts'),
  contractRoute('POST', '/api/flows/{name}/versions/{version}/publish'),
  contractRoute('POST', '/api/flows/{name}/versions/{version}/reject'),
  contractRoute('GET', '/api/lines'),
  contractRoute('GET', '/api/lines/shadowed'),
  contractRoute('POST', '/api/lines/{id}/bind'),
  contractRoute('GET', '/api/calls'),
  contractRoute('GET', '/api/calls/{id}'),
  contractRoute('GET', '/api/events'),
];

/**
 * Routes the foundation's reference feature (features/states) and the live cache use that the
 * contract does not have. Feature code outside those must not call them (endpoints.test.ts).
 */
export const foundationRoutes: readonly Route[] = [
  contractRoute('PUT', '/api/me/presence'),
  contractRoute('GET', '/api/health'),
  // The agent desk (gateway agent_api.py, permission desk.handle). Only features/desk and live/ may call them.
  contractRoute('PUT', '/api/agent/presence'),
  contractRoute('POST', '/api/agent/heartbeat'),
  contractRoute('POST', '/api/agent/leaving'),
  contractRoute('GET', '/api/agent/escalations/offers'),
  contractRoute('GET', '/api/agent/escalations/mine'),
  contractRoute('POST', '/api/agent/escalations/{eid}/accept'),
  contractRoute('POST', '/api/agent/escalations/{eid}/decline'),
  contractRoute('POST', '/api/agent/escalations/{eid}/say'),
  contractRoute('POST', '/api/agent/escalations/{eid}/end'),
  contractRoute('POST', '/api/agent/escalations/{eid}/end-call'),
  contractRoute('POST', '/api/agent/escalations/{eid}/transfer'),
  contractRoute('GET', '/api/agent/escalations/{eid}/transfer-targets'),
  contractRoute('POST', '/api/agent/wrapup'),
  contractRoute('GET', '/api/agent/aside'),
];

/** Supervisor listen-in, whisper (permission calls.monitor) and take-over (calls.take_over), gateway agent_api.py. Only features/monitor may call them. */
export const monitorRoutes: readonly Route[] = [
  contractRoute('POST', '/api/calls/{id}/monitor'),
  contractRoute('DELETE', '/api/calls/{id}/monitor'),
  contractRoute('POST', '/api/calls/{id}/monitor/renew'),
  contractRoute('POST', '/api/calls/{id}/take-over'),
];

/**
 * Staff review of a pending action, coaching the assistant and correcting a captured field (gateway agent_api.py, permissions
 * approvals.decide, calls.coach and calls.correct).
 * Only features/approvals and features/alerts may call them.
 */
export const hitlRoutes: readonly Route[] = [
  contractRoute('GET', '/api/approvals'),
  contractRoute('POST', '/api/approvals/{rid}/claim'),
  contractRoute('POST', '/api/approvals/{rid}/decide'),
  contractRoute('POST', '/api/calls/{id}/coach'),
  contractRoute('GET', '/api/calls/{id}/correction'),
  contractRoute('POST', '/api/calls/{id}/correct'),
];

/** Admin retrieval settings (synapse/console/retrieval_api.py, permissions retrieval.read and retrieval.write). Only features/policies may call them. */
export const retrievalRoutes: readonly Route[] = [
  contractRoute('GET', '/api/retrieval/settings'),
  contractRoute('PUT', '/api/retrieval/settings/{scope}'),
];

/**
 * The builder assistant's admin routes (console gateway studio_api.py, action studio.chat). Not in the slice contract; only features/builder may call them.
 * Not served by the gateway: reject, status.
 */
export const assistantRoutes: readonly Route[] = [
  contractRoute('POST', '/api/studio/chat/sessions'),
  contractRoute('DELETE', '/api/studio/chat/sessions/{s}'),
  contractRoute('POST', '/api/studio/chat/sessions/{s}/messages'),
  contractRoute('GET', '/api/studio/chat/sessions/{s}/messages'),
  contractRoute('GET', '/api/studio/chat/sessions/{s}/proposals'),
  contractRoute('POST', '/api/studio/chat/sessions/{s}/proposals/{p}/accept'),
  contractRoute('POST', '/api/studio/chat/transcribe'),
  contractRoute('GET', '/api/studio/drafts/{kind}/{name}'),
  contractRoute('POST', '/api/studio/drafts/{kind}/{name}/submit'),
  contractRoute('PUT', '/api/studio/drafts/flow/{name}'),
  contractRoute('GET', '/api/studio/flow-catalogue'),
  contractRoute('POST', '/api/studio/flow-check'),
  contractRoute('GET', '/api/studio/blocks'),
  contractRoute('GET', '/api/studio/blocks/flow/{name}/versions/{version}'),
];
