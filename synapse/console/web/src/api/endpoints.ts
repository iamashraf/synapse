import { parseCall, parseCallList, parseMe, parseMyStats, parsePresenceAck, parseQueueList, parseTeam } from './schemas';
import type { PresenceAck } from './types';
import type { Parser } from './validate';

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
  /** Type only. Never set at run time. */
  readonly bodyType?: Body;
}

function endpoint<P extends string, Response, Body = never>(
  key: string,
  method: Method,
  path: P,
  parse: Parser<Response>,
): Endpoint<P, Body, Response> {
  return { key, method, path, parse };
}

/**
 * Modelled endpoints: the ones with a response parser. Add yours here, next to its parser in
 * schemas.ts, and make sure its method and path are in `routeCatalogue` below.
 */
export const endpoints = {
  me: endpoint('me', 'GET', '/api/me', parseMe),
  myStats: endpoint('myStats', 'GET', '/api/me/stats', parseMyStats),
  setMyPresence: endpoint<'/api/me/presence', PresenceAck, { readonly presence: 'ready' | 'not_ready' }>(
    'setMyPresence',
    'PUT',
    '/api/me/presence',
    parsePresenceAck,
  ),
  queue: endpoint('queue', 'GET', '/api/queue', parseQueueList),
  calls: endpoint('calls', 'GET', '/api/calls', parseCallList),
  call: endpoint('call', 'GET', '/api/calls/{cid}', parseCall),
  team: endpoint('team', 'GET', '/api/team', parseTeam),
} as const;

export interface Route {
  readonly method: Method;
  readonly path: string;
}

/**
 * Every route in spec 5.3. Later, a test compares this list with api/openapi.json (spec 6.2).
 * A route here without an entry in `endpoints` has no response model yet.
 */
export const routeCatalogue: readonly Route[] = [
  { method: 'GET', path: '/api/me' },
  { method: 'GET', path: '/api/me/stats' },
  { method: 'PUT', path: '/api/me/presence' },
  { method: 'GET', path: '/api/events' },
  { method: 'GET', path: '/api/queue' },
  { method: 'POST', path: '/api/escalations/{eid}/accept' },
  { method: 'POST', path: '/api/escalations/{eid}/decline' },
  { method: 'POST', path: '/api/consults/{kid}/decision' },
  { method: 'GET', path: '/api/calls' },
  { method: 'GET', path: '/api/calls/{cid}' },
  { method: 'GET', path: '/api/calls/{cid}/context' },
  { method: 'GET', path: '/api/calls/{cid}/memory' },
  { method: 'POST', path: '/api/calls/{cid}/media-token' },
  { method: 'POST', path: '/api/calls/{cid}/actions/{name}' },
  { method: 'POST', path: '/api/calls/{cid}/hold' },
  { method: 'POST', path: '/api/calls/{cid}/handback' },
  { method: 'POST', path: '/api/calls/{cid}/end' },
  { method: 'POST', path: '/api/calls/{cid}/notes' },
  { method: 'PUT', path: '/api/calls/{cid}/wrapup' },
  { method: 'POST', path: '/api/calls/{cid}/whisper-text' },
  { method: 'POST', path: '/api/calls/{cid}/takeover' },
  { method: 'POST', path: '/api/calls/{cid}/interventions' },
  { method: 'DELETE', path: '/api/calls/{cid}/listen' },
  { method: 'GET', path: '/api/team' },
  { method: 'GET', path: '/api/metrics' },
  { method: 'PUT', path: '/api/agents/{uid}/presence' },
  { method: 'GET', path: '/api/reviews' },
  { method: 'GET', path: '/api/reviews/{cid}' },
  { method: 'POST', path: '/api/reviews/{cid}/score' },
  { method: 'GET', path: '/api/knowledge/answers' },
  { method: 'GET', path: '/api/knowledge/answers/{aid}' },
  { method: 'POST', path: '/api/knowledge/answers/{aid}/verdict' },
  { method: 'GET', path: '/api/knowledge/documents' },
  { method: 'GET', path: '/api/knowledge/documents/{doc}' },
  { method: 'POST', path: '/api/knowledge/documents/{doc}/approve' },
  { method: 'POST', path: '/api/knowledge/documents/{doc}/reject' },
  { method: 'GET', path: '/api/admin/users' },
  { method: 'GET', path: '/api/admin/users/{uid}' },
  { method: 'PATCH', path: '/api/admin/users/{uid}' },
  { method: 'DELETE', path: '/api/admin/users/{uid}/sessions' },
  { method: 'GET', path: '/api/admin/routing' },
  { method: 'PUT', path: '/api/admin/routing' },
  { method: 'GET', path: '/api/admin/ai' },
  { method: 'GET', path: '/api/admin/ai/{agent}' },
  { method: 'POST', path: '/api/admin/ai/requests' },
  { method: 'GET', path: '/api/admin/knowledge' },
  { method: 'GET', path: '/api/admin/settings' },
  { method: 'GET', path: '/api/admin/health' },
  { method: 'GET', path: '/api/admin/usage' },
  { method: 'GET', path: '/api/admin/privacy/requests' },
  { method: 'POST', path: '/api/admin/privacy/erase' },
  { method: 'GET', path: '/api/audit' },
  { method: 'GET', path: '/api/audit/export' },
  { method: 'GET', path: '/healthz' },
];
