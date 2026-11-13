/**
 * The fixture adapter: a Transport that answers from typed fake data, so every screen can be built
 * and shown with no backend. It goes through the same request(), JSON and shape checks as the real
 * thing, and it can be told to be slow, empty, broken or forbidden (see Scenario).
 */
import type { Method } from '../endpoints';
import type { Transport, TransportRequest } from '../transport';
import { fixtureLatency, getFixtureUser } from './control';
import { callList, fixtureCalls, fixtureQueues, fixtureStats, fixtureTeam, fixtureUsers } from './data';
import type { Me, PresenceAck } from '../types';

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

/** The contract's GET /api/me body: the flat UI session written back to its wire shape. */
function meWire({ id, name, role, liveUpdates, ...rest }: Me) {
  return { user: { id, name, role }, ...rest, live_updates: liveUpdates };
}

/** The contract's error body. */
function failure(status: number, code: string, message: string): Reply {
  return { status, body: { error: { code, message, ref: 'e-7f31c2' } } };
}

/** Presence the agent set in this session. Reset by reloading. */
let myPresence: PresenceAck['presence'] = 'ready';

const routes: readonly Route[] = [
  route('GET', '/api/me', () => ({ status: 200, body: meWire(fixtureUsers[getFixtureUser()]) })),
  route('GET', '/api/me/stats', () => ({ status: 200, body: fixtureStats })),
  route('PUT', '/api/me/presence', ({ body }) => {
    const wanted = (body as { presence?: unknown } | undefined)?.presence;
    if (wanted !== 'ready' && wanted !== 'not_ready') return failure(422, 'invalid_presence', 'Presence must be ready or not ready.');
    myPresence = wanted;
    return { status: 200, body: { presence: myPresence } };
  }, 'calls.read'),
  route('GET', '/api/queue', ({ empty }) => ({
    status: 200,
    body: empty ? { queues: [] } : fixtureQueues,
  })),
  route('GET', '/api/calls', ({ empty }) => ({ status: 200, body: callList(empty ? [] : fixtureCalls) }), 'calls.watch'),
  route('GET', '/api/calls/{id}', ({ params }) => {
    const found = fixtureCalls.find((call) => call.id === params['id']);
    return found ? { status: 200, body: found } : failure(404, 'not_found', 'There is no such call.');
  }, 'calls.watch'),
  route('GET', '/api/team', ({ empty }) => ({ status: 200, body: empty ? { members: [] } : fixtureTeam }), 'calls.watch'),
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
    return failure(500, 'internal', 'Fixture failure');
  }
  if (request.scenario === 'forbidden') return failure(403, 'forbidden', 'Your role cannot do this.');

  for (const candidate of routes) {
    if (candidate.method !== request.method) continue;
    const match = candidate.pattern.exec(path);
    if (!match) continue;
    const permissions = fixtureUsers[getFixtureUser()].permissions;
    // A scenario shows a state on purpose, whatever the role, so it skips the permission check.
    if (request.scenario === undefined && candidate.needs !== undefined && !permissions.includes(candidate.needs)) {
      return failure(403, 'forbidden', 'Your role cannot do this.');
    }
    const params = Object.fromEntries(candidate.names.map((name, index) => [name, decodeURIComponent(match[index + 1] ?? '')]));
    const body: unknown = request.body === undefined ? undefined : JSON.parse(request.body);
    return candidate.handle({ params, body, permissions, empty: request.scenario === 'empty' });
  }
  return failure(404, 'not_found', 'There is no such route.');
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
