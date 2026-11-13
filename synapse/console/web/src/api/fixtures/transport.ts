/**
 * The fixture adapter: a Transport that answers from typed fake data, so every screen can be built
 * and shown with no backend. It goes through the same request(), JSON and shape checks as the real
 * thing, and it can be told to be slow, empty, broken or forbidden (see Scenario).
 */
import type { Method } from '../endpoints';
import type { Transport, TransportRequest } from '../transport';
import { fixtureLatency, getFixtureUser } from './control';
import { callList, fixtureCalls, fixtureQueues, fixtureStats, fixtureTeam, fixtureUsers } from './data';
import type { PresenceAck } from '../types';

interface Reply {
  readonly status: number;
  readonly body?: unknown;
}

interface Context {
  readonly params: Readonly<Record<string, string>>;
  readonly body: unknown;
  readonly permissions: readonly string[];
  readonly empty: boolean;
}

interface Route {
  readonly method: Method;
  readonly pattern: RegExp;
  readonly names: readonly string[];
  /** Permission the caller must hold, else 403. Omit for any signed-in user. */
  readonly needs?: string;
  readonly handle: (context: Context) => Reply;
}

function route(method: Method, path: string, handle: Route['handle'], needs?: string): Route {
  const names: string[] = [];
  const source = path.replace(/\{(\w+)\}/g, (_, name: string) => {
    names.push(name);
    return '([^/]+)';
  });
  return { method, pattern: new RegExp(`^${source}$`), names, handle, ...(needs === undefined ? {} : { needs }) };
}

/** Presence the agent set in this session. Reset by reloading. */
let myPresence: PresenceAck['presence'] = 'ready';

const routes: readonly Route[] = [
  route('GET', '/api/me', () => ({ status: 200, body: fixtureUsers[getFixtureUser()] })),
  route('GET', '/api/me/stats', () => ({ status: 200, body: fixtureStats })),
  route('PUT', '/api/me/presence', ({ body }) => {
    const wanted = (body as { presence?: unknown } | undefined)?.presence;
    if (wanted !== 'ready' && wanted !== 'not_ready') return { status: 422, body: { code: 'invalid_presence' } };
    myPresence = wanted;
    return { status: 200, body: { presence: myPresence } };
  }, 'agent.presence.set'),
  route('GET', '/api/queue', ({ empty }) => ({
    status: 200,
    body: empty ? { queues: [] } : fixtureQueues,
  })),
  route('GET', '/api/calls', ({ empty }) => ({ status: 200, body: callList(empty ? [] : fixtureCalls) }), 'call.view_live'),
  route('GET', '/api/calls/{cid}', ({ params }) => {
    const found = fixtureCalls.find((call) => call.id === params['cid']);
    return found ? { status: 200, body: found } : { status: 404, body: { code: 'not_found' } };
  }, 'call.view_live'),
  route('GET', '/api/team', ({ empty }) => ({ status: 200, body: empty ? { members: [] } : fixtureTeam }), 'team.view'),
];

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

function respond({ status, body }: Reply): Response {
  const text = body === undefined ? '' : JSON.stringify(body);
  return new Response(text, { status, headers: { 'Content-Type': 'application/json' } });
}

function handle(request: TransportRequest): Reply {
  const path = new URL(request.url, 'http://fixture.invalid').pathname;
  if (request.scenario === 'error') {
    return { status: 500, body: { code: 'internal', message: 'Fixture failure', ref: 'e-7f31c2' } };
  }
  if (request.scenario === 'forbidden') return { status: 403, body: { code: 'forbidden' } };

  for (const candidate of routes) {
    if (candidate.method !== request.method) continue;
    const match = candidate.pattern.exec(path);
    if (!match) continue;
    const permissions = fixtureUsers[getFixtureUser()].permissions;
    // A scenario shows a state on purpose, whatever the role, so it skips the permission check.
    if (request.scenario === undefined && candidate.needs !== undefined && !permissions.includes(candidate.needs)) {
      return { status: 403, body: { code: 'forbidden' } };
    }
    const params = Object.fromEntries(candidate.names.map((name, index) => [name, decodeURIComponent(match[index + 1] ?? '')]));
    const body: unknown = request.body === undefined ? undefined : JSON.parse(request.body);
    return candidate.handle({ params, body, permissions, empty: request.scenario === 'empty' });
  }
  return { status: 404, body: { code: 'not_found' } };
}

export const fixtureTransport: Transport = async (request) => {
  if (request.scenario === 'hang') {
    // Never answers. Only an abort ends it, like a request to a stalled server.
    return new Promise<Response>((_, reject) => {
      if (request.signal.aborted) reject(new DOMException('Aborted', 'AbortError'));
      request.signal.addEventListener('abort', () => {
        reject(new DOMException('Aborted', 'AbortError'));
      });
    });
  }
  await wait(fixtureLatency(request.scenario === 'slow'), request.signal);
  return respond(handle(request));
};
