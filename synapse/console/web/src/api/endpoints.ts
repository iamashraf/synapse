import {
  parseAcceptHandoff, parseAgentPresenceAck, parseDeclineAck, parseOfferList, parseWrapupAck,
  parseCallDetail, parseCallList, parseCatalogue, parseDraftAck, parseFlowList, parseHealth, parseFlowVersion, parseLine, parseLineList,
  parseLoginResult, parseMe, parseMyStats, parseRetrievalList, parseRetrievalSaved, parsePresenceAck, parsePublishResult, parseQueueList, parseTeam, parseValidation,
} from './schemas';
import {
  parseAcceptResult, parseAssistantStatus, parseChatMessages, parseChatSession, parseMessageAck, parseProposals, parseRejectResult,
} from './assistantSchemas';
import type { RetrievalBody } from './types';
import type { AcceptBody, AgentPresenceAck, WrapupBody, BindBody, ChatMessageBody, DraftBody, FlowGraph, LoginBody, PresenceAck } from './types';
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
  myStats: endpoint('myStats', 'GET', '/api/me/stats', parseMyStats),
  setMyPresence: endpoint<'/api/me/presence', PresenceAck, { readonly presence: 'ready' | 'not_ready' }>(
    'setMyPresence',
    'PUT',
    '/api/me/presence',
    parsePresenceAck,
  ),
  queue: endpoint('queue', 'GET', '/api/queue', parseQueueList),
  calls: endpoint('calls', 'GET', '/api/calls', parseCallList, 'state=live'),
  call: endpoint('call', 'GET', '/api/calls/{id}', parseCallDetail),
  health: endpoint('health', 'GET', '/api/health', parseHealth),
  team: endpoint('team', 'GET', '/api/team', parseTeam),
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
  assistantStatus: endpoint('assistantStatus', 'GET', '/api/assistant/status', parseAssistantStatus),
  assistantSessionCreate: endpoint('assistantSessionCreate', 'POST', '/api/assistant/sessions', parseChatSession),
  assistantSessionEnd: endpoint('assistantSessionEnd', 'DELETE', '/api/assistant/sessions/{sid}', parseChatSession),
  assistantMessagePost: endpoint<'/api/assistant/sessions/{sid}/messages', ReturnType<typeof parseMessageAck>, ChatMessageBody>(
    'assistantMessagePost', 'POST', '/api/assistant/sessions/{sid}/messages', parseMessageAck,
  ),
  // The first page only: the client has no per-call query string, so there is no cursor (see the report).
  assistantMessages: endpoint('assistantMessages', 'GET', '/api/assistant/sessions/{sid}/messages', parseChatMessages, 'limit=100'),
  assistantProposals: endpoint('assistantProposals', 'GET', '/api/assistant/sessions/{sid}/proposals', parseProposals),
  assistantAccept: endpoint<'/api/assistant/sessions/{sid}/proposals/{pid}/accept', ReturnType<typeof parseAcceptResult>, AcceptBody>(
    'assistantAccept', 'POST', '/api/assistant/sessions/{sid}/proposals/{pid}/accept', parseAcceptResult,
  ),
  assistantReject: endpoint('assistantReject', 'POST', '/api/assistant/sessions/{sid}/proposals/{pid}/reject', parseRejectResult),
  lines: endpoint('lines', 'GET', '/api/lines', parseLineList),
  bindLine: endpoint<'/api/lines/{id}/bind', ReturnType<typeof parseLine>, BindBody>('bindLine', 'POST', '/api/lines/{id}/bind', parseLine),
  retrieval: endpoint('retrieval', 'GET', '/api/retrieval/settings', parseRetrievalList),
  saveRetrieval: endpoint<'/api/retrieval/settings/{scope}', ReturnType<typeof parseRetrievalSaved>, RetrievalBody>(
    'saveRetrieval', 'PUT', '/api/retrieval/settings/{scope}', parseRetrievalSaved,
  ),
  agentPresence: endpoint<'/api/agent/presence', AgentPresenceAck, { readonly state: AgentPresenceAck['state'] }>(
    'agentPresence', 'PUT', '/api/agent/presence', parseAgentPresenceAck,
  ),
  agentHeartbeat: endpoint('agentHeartbeat', 'POST', '/api/agent/heartbeat', nothing),
  agentOffers: endpoint('agentOffers', 'GET', '/api/agent/escalations/offers', parseOfferList),
  agentAccept: endpoint('agentAccept', 'POST', '/api/agent/escalations/{eid}/accept', parseAcceptHandoff),
  agentDecline: endpoint('agentDecline', 'POST', '/api/agent/escalations/{eid}/decline', parseDeclineAck),
  agentWrapup: endpoint<'/api/agent/wrapup', ReturnType<typeof parseWrapupAck>, WrapupBody>('agentWrapup', 'POST', '/api/agent/wrapup', parseWrapupAck),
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
  contractRoute('GET', '/api/me/stats'),
  contractRoute('PUT', '/api/me/presence'),
  contractRoute('GET', '/api/queue'),
  contractRoute('GET', '/api/team'),
  contractRoute('GET', '/api/health'),
  // The agent desk (gateway agent_api.py, permission desk.handle). Only features/desk and live/ may call them.
  contractRoute('PUT', '/api/agent/presence'),
  contractRoute('POST', '/api/agent/heartbeat'),
  contractRoute('GET', '/api/agent/escalations/offers'),
  contractRoute('POST', '/api/agent/escalations/{eid}/accept'),
  contractRoute('POST', '/api/agent/escalations/{eid}/decline'),
  contractRoute('POST', '/api/agent/wrapup'),
];

/** Admin retrieval settings (synapse/console/retrieval_api.py, permissions retrieval.read and retrieval.write). Only features/policies may call them. */
export const retrievalRoutes: readonly Route[] = [
  contractRoute('GET', '/api/retrieval/settings'),
  contractRoute('PUT', '/api/retrieval/settings/{scope}'),
];

/**
 * The builder assistant's admin routes (branch track-builder-chat). Not in the slice contract; only features/builder may call them.
 * Not modelled: GET session, GET one proposal, gate-request confirm, and the machine-only tool route.
 */
export const assistantRoutes: readonly Route[] = [
  contractRoute('GET', '/api/assistant/status'),
  contractRoute('POST', '/api/assistant/sessions'),
  contractRoute('DELETE', '/api/assistant/sessions/{sid}'),
  contractRoute('POST', '/api/assistant/sessions/{sid}/messages'),
  contractRoute('GET', '/api/assistant/sessions/{sid}/messages'),
  contractRoute('GET', '/api/assistant/sessions/{sid}/proposals'),
  contractRoute('POST', '/api/assistant/sessions/{sid}/proposals/{pid}/accept'),
  contractRoute('POST', '/api/assistant/sessions/{sid}/proposals/{pid}/reject'),
];
