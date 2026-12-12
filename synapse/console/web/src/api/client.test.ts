import { describe, expect, it, vi } from 'vitest';
import { buildUrl, request, setCsrfToken, setTransport } from './client';
import { endpoints } from './endpoints';
import { ApiError } from './errors';
import type { Transport, TransportRequest } from './transport';

function json(status: number, body: unknown): Response {
  return new Response(body === undefined ? '' : JSON.stringify(body), { status });
}

function fake(reply: () => Response | Promise<Response>) {
  const calls: TransportRequest[] = [];
  const transport: Transport = (req) => {
    calls.push(req);
    return Promise.resolve(reply());
  };
  setTransport(transport);
  return calls;
}

const me = {
  user: { id: 'u1', name: 'Test', role: 'agent' }, permissions: ['calls.read'], nav: [], csrf: 'c', live_updates: true,
};

async function failure(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (error) {
    if (error instanceof ApiError) return error;
    throw error;
  }
  throw new Error('expected the request to fail');
}

describe('request', () => {
  it('maps a body read that is cut off after the headers to an ApiError', async () => {
    setTransport(() => Promise.resolve({ ok: true, status: 200, text: () => Promise.reject(new DOMException('cut', 'TimeoutError')) } as unknown as Response));
    expect((await failure(request(endpoints.me, { timeoutMs: 1 }))).kind).toBe('network');
  });

  it('asks for JSON, returns the parsed and checked body, and sends no CSRF header on GET', async () => {
    setCsrfToken('secret');
    const calls = fake(() => json(200, me));
    const result = await request(endpoints.me);
    expect(result).toEqual({ id: 'u1', name: 'Test', role: 'agent', permissions: ['calls.read'], nav: [], csrf: 'c', liveUpdates: true, roles: ['agent'], home: null, passwordChangeRequired: false });
    expect(calls[0]?.method).toBe('GET');
    expect(calls[0]?.url).toBe('/api/me');
    expect(calls[0]?.headers['Accept']).toBe('application/json');
    expect(calls[0]?.headers['X-CSRF-Token']).toBeUndefined();
  });

  it('sends JSON and the CSRF header on a write', async () => {
    setCsrfToken('secret');
    const calls = fake(() => json(200, { presence: 'ready' }));
    await request(endpoints.setMyPresence, { body: { presence: 'ready' } });
    expect(calls[0]?.headers['X-CSRF-Token']).toBe('secret');
    expect(calls[0]?.headers['Content-Type']).toBe('application/json');
    expect(calls[0]?.body).toBe('{"presence":"ready"}');
  });

  it('drops caller Accept, Content-Type and CSRF headers whatever their case', async () => {
    const calls = fake(() => json(200, { presence: 'ready' }));
    setCsrfToken('secret');
    await request(endpoints.setMyPresence, { body: { presence: 'ready' }, headers: { accept: 'text/html', 'content-type': 'text/plain', 'x-csrf-token': 'forged' } });
    expect(Object.keys(calls[0]?.headers ?? {}).sort()).toEqual(['Accept', 'Content-Type', 'X-CSRF-Token']);
    expect(calls[0]?.headers['Accept']).toBe('application/json');
    setCsrfToken(undefined);
  });

  it('rejects a missing path param as a plain error, not a retryable network error', async () => {
    const calls = fake(() => json(200, {}));
    // @ts-expect-error the params are required for this path
    const error: unknown = await request(endpoints.agentSay, { body: { text: 'x' } }).catch((cause: unknown) => cause);
    expect(error).not.toBeInstanceOf(ApiError);
    expect(calls).toHaveLength(0);
  });

  it('sends extra headers such as If-Match, but never lets them replace the CSRF header', async () => {
    setCsrfToken('secret');
    const calls = fake(() => json(200, { presence: 'ready' }));
    await request(endpoints.setMyPresence, { body: { presence: 'ready' }, headers: { 'If-Match': '"3"', 'X-CSRF-Token': 'forged' } });
    expect(calls[0]?.headers['If-Match']).toBe('"3"');
    expect(calls[0]?.headers['X-CSRF-Token']).toBe('secret');
  });

  it('passes keepalive to the transport only when asked, and fetch gets it', async () => {
    const calls = fake(() => json(200, { presence: 'ready' }));
    await request(endpoints.setMyPresence, { body: { presence: 'ready' } });
    await request(endpoints.setMyPresence, { body: { presence: 'ready' }, keepalive: true });
    expect([calls[0]?.keepalive, calls[1]?.keepalive]).toEqual([undefined, true]);
    const { fetchTransport } = await import('./transport');
    const spy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(json(200, {}));
    const sent = calls[1];
    if (!sent) throw new Error('no request');
    await fetchTransport(sent);
    expect(spy.mock.calls[0]?.[1]?.keepalive).toBe(true);
    spy.mockRestore();
  });

  it('sends the CSRF token as exactly X-CSRF-Token on every non-GET method', async () => {
    setCsrfToken('tok');
    const calls = fake(() => json(200, { presence: 'ready' }));
    await request(endpoints.setMyPresence, { body: { presence: 'ready' } });
    expect(Object.keys(calls[0]?.headers ?? {}).filter((name) => /csrf/i.test(name))).toEqual(['X-CSRF-Token']);
  });

  it('sends request body keys in snake_case and leaves nested data alone', async () => {
    const calls = fake(() => json(200, { presence: 'ready' }));
    await request(endpoints.setMyPresence, { body: { presence: 'ready', baseVersion: 'v1', layout: { askPin: { x: 1 } } } as never });
    expect(JSON.parse(calls[0]?.body ?? '{}')).toEqual({ presence: 'ready', base_version: 'v1', layout: { askPin: { x: 1 } } });
  });

  it('encodes path params', async () => {
    const calls = fake(() => json(404, { error: { code: 'not_found', message: 'No.', ref: 'e-1' } }));
    await failure(request(endpoints.call, { params: { id: 'a/b c' } }));
    expect(calls[0]?.url).toBe('/api/calls/a%2Fb%20c');
  });

  it('maps an error status to one ApiError with the reference, and keeps raw text out of it', async () => {
    fake(() => json(409, { error: { code: 'publish_refused', message: 'stack trace here', ref: 'e-7f31c2', details: { reasons: ['x'] } } }));
    const error = await failure(request(endpoints.me));
    expect(error.kind).toBe('http');
    expect(error.status).toBe(409);
    expect(error.code).toBe('publish_refused');
    expect(error.ref).toBe('e-7f31c2');
    expect(error.details).toEqual({ reasons: ['x'] });
    expect(error.serverMessage).toBe('stack trace here');
    expect(error.message).not.toContain('stack trace');
  });

  it('flags 401 and 403', async () => {
    fake(() => json(403, {}));
    expect((await failure(request(endpoints.me))).forbidden).toBe(true);
    fake(() => json(401, {}));
    expect((await failure(request(endpoints.me))).unauthenticated).toBe(true);
  });

  it('rejects an answer with the wrong shape at the boundary', async () => {
    fake(() => json(200, { ...me, user: { ...me.user, role: 'root' } }));
    const error = await failure(request(endpoints.me));
    expect(error.kind).toBe('shape');
    expect(error.message).toContain('$.user.role');
  });

  it('never retries: a failing POST is sent exactly once', async () => {
    const calls = fake(() => json(500, { error: { code: 'internal', message: 'No.', ref: 'e-1' } }));
    await failure(request(endpoints.setMyPresence, { body: { presence: 'ready' } }));
    expect(calls).toHaveLength(1);
  });

  it('turns a transport failure into a network error', async () => {
    setTransport(() => Promise.reject(new TypeError('Failed to fetch')));
    expect((await failure(request(endpoints.me))).kind).toBe('network');
  });

  it('times out', async () => {
    setTransport(
      (req) =>
        new Promise<Response>((_, reject) => {
          req.signal.addEventListener('abort', () => { reject(new DOMException('Aborted', 'AbortError')); });
        }),
    );
    expect((await failure(request(endpoints.me, { timeoutMs: 10 }))).kind).toBe('timeout');
  });

  it('can be cancelled by the caller', async () => {
    setTransport(
      (req) =>
        new Promise<Response>((_, reject) => {
          req.signal.addEventListener('abort', () => { reject(new DOMException('Aborted', 'AbortError')); });
        }),
    );
    const controller = new AbortController();
    const pending = failure(request(endpoints.me, { signal: controller.signal }));
    controller.abort();
    expect((await pending).kind).toBe('aborted');
  });

  it('passes the fixture scenario through to the transport', async () => {
    const send = vi.fn((_: TransportRequest) => Promise.resolve(json(200, me)));
    setTransport(send);
    await request(endpoints.me, { scenario: 'slow' });
    expect(send.mock.calls[0]?.[0].scenario).toBe('slow');
  });
});

describe('buildUrl', () => {
  it('throws on a missing param instead of sending a broken URL', () => {
    expect(() => buildUrl('/api/calls/{id}', {})).toThrow(/Missing path parameter "id"/);
  });
});
