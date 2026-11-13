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
 * schemas.ts, and make sure its method and path are in `routeCatalogue` (contract) or `foundationRoutes` below.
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
  call: endpoint('call', 'GET', '/api/calls/{id}', parseCall),
  team: endpoint('team', 'GET', '/api/team', parseTeam),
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
];
