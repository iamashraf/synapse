/** The public surface of api/. */
export { request, addFixtureLayer, setCsrfToken, setTransport, setUnauthenticatedHandler, buildUrl, type FixtureLayer, type RequestOptions } from './client';
export { apiQuery, createQueryClient } from './query';
export { assistantRoutes, endpoints, foundationRoutes, monitorRoutes, retrievalRoutes, routeCatalogue, type Endpoint, type Method, type PathParams } from './endpoints';
export { ApiError, isApiError, type ApiErrorKind } from './errors';
export { issuesOf, reasonsOf, staleBase, staleBinding } from './flowErrors';
export { fixtureMode } from './mode';
export { lenientSeq, parseCall, parseCallDetail, seqNum, speaker } from './schemas';
export { arrayOf, bool, field, literal, nullable, num, object, optional, str, ShapeError, type JsonValue, type Parser } from './validate';
export type { Scenario, Transport, TransportRequest } from './transport';
export type {
  AcceptBody,
  AcceptHandoff,
  AgentPresenceAck,
  Heartbeat,
  AcceptResult,
  BindBody,
  ChatMessage,
  ChatMessages,
  ChatSession,
  CallDetail,
  CallList,
  CallSummary,
  Catalogue,
  DraftAck,
  DeclineAck,
  DraftBody,
  FlowEdge,
  FlowGraph,
  FlowIssue,
  FlowLayout,
  FlowList,
  FlowNode,
  FlowState,
  FlowSummary,
  FlowVersion,
  FlowVersionInfo,
  Health,
  Line,
  LineList,
  LoginBody,
  LoginResult,
  Me,
  NavEntry,
  Offer,
  OfferList,
  Permission,
  Presence,
  Proposal,
  ProposalChange,
  PublishResult,
  RetrievalBody,
  RetrievalItem,
  Role,
  StepField,
  StepType,
  Validation,
  WrapupAck,
  SayBody,
  WrapupBody,
  TransferBody,
  TransferOut,
  TransferTargets,
} from './types';
