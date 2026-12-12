import { ApiError } from './errors';
import type { Endpoint, Names, PathParams } from './endpoints';
import { fetchTransport, type Scenario, type Transport, type TransportRequest } from './transport';
import { ShapeError } from './validate';

const DEFAULT_TIMEOUT_MS = 10_000;
const CSRF_HEADER = 'X-CSRF-Token';

/** The CSRF token lives in memory only. Auth sets it from /api/me. */
let csrfToken: string | undefined;
export function setCsrfToken(token: string | undefined): void {
  csrfToken = token;
}
export function getCsrfToken(): string | undefined {
  return csrfToken;
}

/** Called when any request except sign-in and the session read is answered 401 `unauthenticated`: the session is gone. */
let onUnauthenticated: (() => void) | undefined;
export function setUnauthenticatedHandler(next: (() => void) | undefined): void {
  onUnauthenticated = next;
}

let transport: Transport | undefined;

export function setTransport(next: Transport | undefined): void {
  transport = next;
}

/** A feature's fake routes. Answers its own paths, returns undefined for the rest. Features add one only behind the VITE_FIXTURES check. */
export type FixtureLayer = (request: TransportRequest) => Promise<Response | undefined>;
const fixtureLayers: FixtureLayer[] = [];
export function addFixtureLayer(layer: FixtureLayer): void {
  fixtureLayers.push(layer);
}

async function activeTransport(): Promise<Transport> {
  if (transport) return transport;
  // The check is spelled out here so a normal build drops the fixture import entirely.
  if (import.meta.env.VITE_FIXTURES === '1') {
    const { fixtureTransport } = await import('./fixtures/transport');
    transport = async (request) => {
      for (const layer of fixtureLayers) {
        const answer = await layer(request);
        if (answer) return answer;
      }
      return fixtureTransport(request);
    };
  } else {
    transport = fetchTransport;
  }
  return transport;
}

type NeedsParams<P extends string> = [Names<P>] extends [never] ? false : true;

interface CommonOptions {
  readonly signal?: AbortSignal;
  readonly timeoutMs?: number;
  readonly keepalive?: boolean;
  /** Fixture mode only. The real transport ignores it. */
  readonly scenario?: Scenario;
  /** Extra request headers, such as If-Match. They cannot replace Accept, Content-Type or the CSRF header. */
  readonly headers?: Readonly<Record<string, string>>;
}
type ParamsOption<P extends string> = NeedsParams<P> extends true
  ? { readonly params: PathParams<P> }
  : { readonly params?: undefined };
type BodyOption<B> = [B] extends [never] ? { readonly body?: undefined } : { readonly body: B };

export type RequestOptions<P extends string, B> = CommonOptions & ParamsOption<P> & BodyOption<B>;

/** Options may be left out only when the endpoint needs neither params nor a body. */
export type RequestArgs<P extends string, B> =
  NeedsParams<P> extends true ? [options: RequestOptions<P, B>]
  : [B] extends [never] ? [options?: RequestOptions<P, B>]
  : [options: RequestOptions<P, B>];

export interface LooseOptions extends CommonOptions {
  readonly params?: Readonly<Record<string, string>> | undefined;
  readonly body?: unknown;
}

export function buildUrl(path: string, params: Readonly<Record<string, string>> | undefined): string {
  return path.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = params?.[name];
    if (value === undefined) throw new Error(`Missing path parameter "${name}" for ${path}`);
    return encodeURIComponent(value);
  });
}

function parseJson(text: string): unknown {
  if (text === '') return undefined;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

export function httpError(describe: string, status: number, payload: unknown): ApiError {
  const outer = typeof payload === 'object' && payload !== null ? (payload as Record<string, unknown>)['error'] : undefined;
  // The flows API may name a 409 by `reason` rather than `code`, inside `error` or at the top: read both.
  const top = typeof payload === 'object' && payload !== null ? (payload as Record<string, unknown>) : {};
  const fields = typeof outer === 'object' && outer !== null ? (outer as Record<string, unknown>) : top;
  const text = (key: string) => (typeof fields[key] === 'string' ? fields[key] : undefined);
  const details = fields['details'];
  return new ApiError(
    'http',
    `${describe} failed with ${String(status)}`,
    status,
    text('code') ?? text('reason'),
    text('ref'),
    typeof details === 'object' && details !== null && !Array.isArray(details) ? (details as Record<string, unknown>) : undefined,
    text('message'),
  );
}

const toSnake = (name: string) => name.replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`);

/**
 * Request bodies go out in snake_case. Only the top-level keys change: what is inside a value
 * (a flow graph, a layout keyed by node id) is data and is sent as it is.
 */
function toWireBody(body: unknown): unknown {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return body;
  return Object.fromEntries(Object.entries(body).map(([name, value]) => [toSnake(name), value]));
}

export async function sendRequest<Res>(
  endpoint: Endpoint<string, unknown, Res>,
  options: LooseOptions = {},
): Promise<Res> {
  const body = options.body === undefined ? undefined : JSON.stringify(toWireBody(options.body));
  const headers: Record<string, string> = Object.fromEntries(
    Object.entries(options.headers ?? {}).filter(([name]) => !['accept', 'content-type', CSRF_HEADER.toLowerCase()].includes(name.toLowerCase())),
  );
  headers['Accept'] = 'application/json';
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (endpoint.method !== 'GET' && csrfToken !== undefined) headers[CSRF_HEADER] = csrfToken;

  const timeout = AbortSignal.timeout(options.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  const signal = options.signal ? AbortSignal.any([options.signal, timeout]) : timeout;
  const describe = `${endpoint.method} ${endpoint.path}`;

  const fail = (cause: unknown): never => {
    if (options.signal?.aborted) throw new ApiError('aborted', `${describe} was cancelled`);
    if (timeout.aborted) throw new ApiError('timeout', `${describe} timed out`);
    throw new ApiError('network', `${describe} could not reach the server: ${String(cause)}`);
  };
  let response: Awaited<ReturnType<Transport>>;
  let text: string;
  const url = buildUrl(endpoint.path, options.params) + (endpoint.search === undefined ? '' : `?${endpoint.search}`);
  try {
    const transmit = await activeTransport();
    signal.throwIfAborted();
    // A POST must never be repeated, so there is no retry here. TanStack Query decides about GETs.
    response = await transmit({
      method: endpoint.method,
      url,
      headers,
      body,
      signal,
      scenario: options.scenario,
      keepalive: options.keepalive,
    });
    // The signal still governs the body stream: a timeout or abort here must map to ApiError too.
    text = await response.text();
  } catch (cause) {
    return fail(cause);
  }

  const payload = parseJson(text);
  if (!response.ok) {
    const failure = httpError(describe, response.status, payload);
    // Sign-in answers 401 for a wrong password, and the session read already shows the sign-in form.
    if (failure.unauthenticated && failure.code === 'unauthenticated' && endpoint.key !== 'login' && endpoint.key !== 'me') onUnauthenticated?.();
    throw failure;
  }

  try {
    return endpoint.parse(payload);
  } catch (cause) {
    if (cause instanceof ShapeError) {
      throw new ApiError('shape', `${describe} returned an unexpected shape: ${cause.message}`, response.status);
    }
    throw cause;
  }
}

/**
 * The one way to call the console API. JSON in and out, CSRF header on every non-GET, one ApiError
 * type, abort support, a timeout, and a runtime shape check of the answer. It never retries.
 */
export function request<P extends string, B, R>(
  endpoint: Endpoint<P, B, R>,
  ...[options]: RequestArgs<P, B>
): Promise<R> {
  return sendRequest(endpoint, options as unknown as LooseOptions | undefined);
}
