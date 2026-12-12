import {
  parseAcceptHandoff, parseAgentPresenceAck, parseApproval, parseApprovalList, parseCorrectAck, parseCorrectionView, parseHeartbeat, parseAside, parseDecideAck, parseMonitorStart, parseDeclineAck, parseEndAck, parseEndCallAck, parseOfferList, parseRestore, parseSayAck, parseWrapupAck, parseTransferOut, parseTransferTargets,
  parseCallDetail, parseCallList, parseCatalogue, parseDraftAck, parseFlowList, parseHealth, parseFlowVersion, parseLine, parseLineList, parseShadowedLines,
  parseLoginResult, parseMe, parsePresenceAck, parsePublishResult, parseValidation,
} from './schemas';
import {
  parseAcceptResult, parseChatMessages, parseChatSession, parseMessageAck, parseProposals, parseTranscript, parseDraft, parseDraftSaved, parseSubmitResult, parseFlowVersionGraph,
} from './assistantSchemas';
import type { AcceptBody, AgentPresenceAck, CoachCode, CorrectBody, DecideBody, HandBackBody, PageBody, SayBody, TransferBody, WrapupBody, BindBody, ChatMessageBody, DraftBody, FlowGraph, LoginBody, PresenceAck } from './types';
import { nothing, type Parser } from './validate';

export type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export type Names<P extends string> = P extends `${string}{${infer N}}${infer Rest}` ? N | Names<Rest> : never;

export type PathParams<P extends string> = Readonly<Record<Names<P>, string>>;

export interface Endpoint<P extends string, Body, Response> {
  readonly key: string;
  readonly method: Method;
  readonly path: P;
  readonly parse: Parser<Response>;
  readonly search?: string;
  /** Type only. Never set at run time. */
  readonly bodyType?: Body;
}

export function endpoint<P extends string, Body = never, Response = unknown>(
  key: string,
  method: Method,
  path: P,
  parse: Parser<Response>,
  search?: string,
): Endpoint<P, Body, Response> {
  return { key, method, path, parse, ...(search === undefined ? {} : { search }) };
}

/** Endpoints with a response parser. Its method and path must be in `routeCatalogue` or `foundationRoutes`. */
export const endpoints = {
  login: endpoint<'/api/login', LoginBody, ReturnType<typeof parseLoginResult>>('login', 'POST', '/api/login', parseLoginResult),
  logout: endpoint('logout', 'POST', '/api/logout', nothing),
  me: endpoint('me', 'GET', '/api/me', parseMe),
  setMyPresence: endpoint<'/api/me/presence', { readonly presence: 'ready' | 'not_ready' }, PresenceAck>(
    'setMyPresence',
    'PUT',
    '/api/me/presence',
    parsePresenceAck,
  ),
  calls: endpoint('calls', 'GET', '/api/calls', parseCallList, 'state=all'),
  call: endpoint('call', 'GET', '/api/calls/{id}', parseCallDetail),
  health: endpoint('health', 'GET', '/api/health', parseHealth),
  catalogue: endpoint('catalogue', 'GET', '/api/catalogue', parseCatalogue),
  flows: endpoint('flows', 'GET', '/api/flows', parseFlowList),
  flowVersion: endpoint('flowVersion', 'GET', '/api/flows/{name}/versions/{version}', parseFlowVersion),
  validateFlow: endpoint<'/api/flows/validate', { readonly graph: FlowGraph }, ReturnType<typeof parseValidation>>(
    'validateFlow', 'POST', '/api/flows/validate', parseValidation,
  ),
  createDraft: endpoint<'/api/flows/{name}/drafts', DraftBody, ReturnType<typeof parseDraftAck>>(
    'createDraft', 'POST', '/api/flows/{name}/drafts', parseDraftAck,
  ),
  publishVersion: endpoint<'/api/flows/{name}/versions/{version}/publish', { readonly sha256: string }, ReturnType<typeof parsePublishResult>>(
    'publishVersion', 'POST', '/api/flows/{name}/versions/{version}/publish', parsePublishResult,
  ),
  rejectVersion: endpoint<'/api/flows/{name}/versions/{version}/reject', { readonly reason: string }, undefined>(
    'rejectVersion', 'POST', '/api/flows/{name}/versions/{version}/reject', nothing,
  ),
  assistantTranscribe: endpoint<'/api/studio/chat/transcribe', { readonly audio: string }, ReturnType<typeof parseTranscript>>(
    'assistantTranscribe', 'POST', '/api/studio/chat/transcribe', parseTranscript,
  ),
  assistantDraft: endpoint('assistantDraft', 'GET', '/api/studio/drafts/{kind}/{name}', parseDraft),
  assistantDraftSubmit: endpoint<'/api/studio/drafts/{kind}/{name}/submit', { readonly expected_rev: number }, ReturnType<typeof parseSubmitResult>>(
    'assistantDraftSubmit', 'POST', '/api/studio/drafts/{kind}/{name}/submit', parseSubmitResult,
  ),
  studioDraftSave: endpoint<'/api/studio/drafts/flow/{name}', { readonly graph: FlowGraph }, ReturnType<typeof parseDraftSaved>>(
    'studioDraftSave', 'PUT', '/api/studio/drafts/flow/{name}', parseDraftSaved,
  ),
  studioFlowCatalogue: endpoint('studioFlowCatalogue', 'GET', '/api/studio/flow-catalogue', parseCatalogue),
  studioFlowCheck: endpoint<'/api/studio/flow-check', { readonly graph: FlowGraph }, ReturnType<typeof parseValidation>>(
    'studioFlowCheck', 'POST', '/api/studio/flow-check', parseValidation,
  ),
  studioFlowVersion: endpoint('studioFlowVersion', 'GET', '/api/studio/blocks/flow/{name}/versions/{version}', parseFlowVersionGraph),
  assistantSessionCreate: endpoint('assistantSessionCreate', 'POST', '/api/studio/chat/sessions', parseChatSession),
  assistantSessionEnd: endpoint('assistantSessionEnd', 'DELETE', '/api/studio/chat/sessions/{s}', parseChatSession),
  assistantMessagePost: endpoint<'/api/studio/chat/sessions/{s}/messages', ChatMessageBody, ReturnType<typeof parseMessageAck>>(
    'assistantMessagePost', 'POST', '/api/studio/chat/sessions/{s}/messages', parseMessageAck,
  ),
  assistantMessages: endpoint('assistantMessages', 'GET', '/api/studio/chat/sessions/{s}/messages', parseChatMessages, 'limit=100'),
  assistantProposals: endpoint('assistantProposals', 'GET', '/api/studio/chat/sessions/{s}/proposals', parseProposals),
  assistantAccept: endpoint<'/api/studio/chat/sessions/{s}/proposals/{p}/accept', AcceptBody, ReturnType<typeof parseAcceptResult>>(
    'assistantAccept', 'POST', '/api/studio/chat/sessions/{s}/proposals/{p}/accept', parseAcceptResult,
  ),
  lines: endpoint('lines', 'GET', '/api/lines', parseLineList),
  shadowedLines: endpoint('shadowedLines', 'GET', '/api/lines/shadowed', parseShadowedLines),
  bindLine: endpoint<'/api/lines/{id}/bind', BindBody, ReturnType<typeof parseLine>>('bindLine', 'POST', '/api/lines/{id}/bind', parseLine),
  agentPresence: endpoint<'/api/agent/presence', { readonly state: AgentPresenceAck['state']; readonly reason?: string }, AgentPresenceAck>(
    'agentPresence', 'PUT', '/api/agent/presence', parseAgentPresenceAck,
  ),
  agentHeartbeat: endpoint<'/api/agent/heartbeat', PageBody, ReturnType<typeof parseHeartbeat>>('agentHeartbeat', 'POST', '/api/agent/heartbeat', parseHeartbeat),
  agentLeaving: endpoint<'/api/agent/leaving', PageBody, ReturnType<typeof parseSayAck>>('agentLeaving', 'POST', '/api/agent/leaving', parseSayAck),
  agentOffers: endpoint('agentOffers', 'GET', '/api/agent/escalations/offers', parseOfferList),
  agentMine: endpoint('agentMine', 'GET', '/api/agent/escalations/mine', parseRestore),
  agentAccept: endpoint('agentAccept', 'POST', '/api/agent/escalations/{eid}/accept', parseAcceptHandoff),
  agentDecline: endpoint('agentDecline', 'POST', '/api/agent/escalations/{eid}/decline', parseDeclineAck),
  agentSay: endpoint<'/api/agent/escalations/{eid}/say', SayBody, ReturnType<typeof parseSayAck>>(
    'agentSay', 'POST', '/api/agent/escalations/{eid}/say', parseSayAck,
  ),
  agentAside: endpoint('agentAside', 'GET', '/api/agent/aside', parseAside),
  monitorStart: endpoint<'/api/calls/{id}/monitor', { readonly mode: 'listen' | 'whisper' }, ReturnType<typeof parseMonitorStart>>(
    'monitorStart', 'POST', '/api/calls/{id}/monitor', parseMonitorStart,
  ),
  monitorStop: endpoint('monitorStop', 'DELETE', '/api/calls/{id}/monitor', nothing),
  monitorRenew: endpoint('monitorRenew', 'POST', '/api/calls/{id}/monitor/renew', nothing),
  takeOver: endpoint('takeOver', 'POST', '/api/calls/{id}/take-over', parseAcceptHandoff),
  endCall: endpoint('endCall', 'POST', '/api/calls/{id}/end', parseEndCallAck),
  agentEnd: endpoint<'/api/agent/escalations/{eid}/end', HandBackBody | undefined, ReturnType<typeof parseEndAck>>('agentEnd', 'POST', '/api/agent/escalations/{eid}/end', parseEndAck),
  agentEndCall: endpoint('agentEndCall', 'POST', '/api/agent/escalations/{eid}/end-call', parseEndAck),
  agentTransferTargets: endpoint('agentTransferTargets', 'GET', '/api/agent/escalations/{eid}/transfer-targets', parseTransferTargets),
  agentTransfer: endpoint<'/api/agent/escalations/{eid}/transfer', TransferBody, ReturnType<typeof parseTransferOut>>(
    'agentTransfer', 'POST', '/api/agent/escalations/{eid}/transfer', parseTransferOut,
  ),
  agentWrapup: endpoint<'/api/agent/wrapup', WrapupBody, ReturnType<typeof parseWrapupAck>>('agentWrapup', 'POST', '/api/agent/wrapup', parseWrapupAck),
  approvals: endpoint('approvals', 'GET', '/api/approvals', parseApprovalList),
  approvalClaim: endpoint<'/api/approvals/{rid}/claim', { readonly version: number }, ReturnType<typeof parseApproval>>(
    'approvalClaim', 'POST', '/api/approvals/{rid}/claim', parseApproval,
  ),
  approvalDecide: endpoint<'/api/approvals/{rid}/decide', DecideBody, ReturnType<typeof parseDecideAck>>(
    'approvalDecide', 'POST', '/api/approvals/{rid}/decide', parseDecideAck,
  ),
  coachCall: endpoint<'/api/calls/{id}/coach', { readonly code: CoachCode }, undefined>('coachCall', 'POST', '/api/calls/{id}/coach', nothing),
  callCorrection: endpoint('callCorrection', 'GET', '/api/calls/{id}/correction', parseCorrectionView),
  callCorrect: endpoint<'/api/calls/{id}/correct', CorrectBody, ReturnType<typeof parseCorrectAck>>('callCorrect', 'POST', '/api/calls/{id}/correct', parseCorrectAck),
} as const;

export interface Route {
  readonly method: Method;
  readonly path: string;
}

const contractRoute = (method: Method, path: string): Route => ({ method, path });

/** Exactly the routes of the slice contract. A test pins this list. A route without an `endpoints` entry has no response model. */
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

/** Routes the reference feature and the live cache use that the contract lacks. Feature code outside those must not call them (endpoints.test.ts). */
export const foundationRoutes: readonly Route[] = [
  contractRoute('PUT', '/api/me/presence'),
  contractRoute('GET', '/api/health'),
  // The agent desk (gateway agent_api.py, permission desk.handle).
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

/** Supervisor listen-in, whisper (permission calls.monitor) take-over (calls.take_over) and end call (calls.end), gateway agent_api.py. */
export const monitorRoutes: readonly Route[] = [
  contractRoute('POST', '/api/calls/{id}/monitor'),
  contractRoute('DELETE', '/api/calls/{id}/monitor'),
  contractRoute('POST', '/api/calls/{id}/monitor/renew'),
  contractRoute('POST', '/api/calls/{id}/take-over'),
  contractRoute('POST', '/api/calls/{id}/end'),
];

/** Staff review, coaching and card correction (gateway agent_api.py). */
export const hitlRoutes: readonly Route[] = [
  contractRoute('GET', '/api/approvals'),
  contractRoute('POST', '/api/approvals/{rid}/claim'),
  contractRoute('POST', '/api/approvals/{rid}/decide'),
  contractRoute('POST', '/api/calls/{id}/coach'),
  contractRoute('GET', '/api/calls/{id}/correction'),
  contractRoute('POST', '/api/calls/{id}/correct'),
];

/** Admin retrieval settings (synapse/console/retrieval_api.py, permissions retrieval.read and retrieval.write). */
export const retrievalRoutes: readonly Route[] = [
  contractRoute('GET', '/api/retrieval/settings'),
  contractRoute('PUT', '/api/retrieval/settings/{scope}'),
];

/** The builder assistant's admin routes (studio_api.py). */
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
