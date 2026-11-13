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
  id: 'u1', name: 'Test', roles: ['agent'], skills: [], dataTier: 'full', permissions: [], nav: [], csrf: 'c', liveUpdates: true,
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
  it('asks for JSON, returns the parsed and checked body, and sends no CSRF header on GET', async () => {
    setCsrfToken('secret');
    const calls = fake(() => json(200, me));
    const result = await request(endpoints.me);
    expect(result.name).toBe('Test');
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

  it('encodes path params', async () => {
    const calls = fake(() => json(404, { code: 'not_found' }));
    await failure(request(endpoints.call, { params: { cid: 'a/b c' } }));
    expect(calls[0]?.url).toBe('/api/calls/a%2Fb%20c');
  });

  it('maps an error status to one ApiError with the reference, and keeps raw text out of it', async () => {
    fake(() => json(500, { code: 'internal', message: 'stack trace here', ref: 'e-7f31c2' }));
    const error = await failure(request(endpoints.me));
    expect(error.kind).toBe('http');
    expect(error.status).toBe(500);
    expect(error.code).toBe('internal');
    expect(error.reference).toBe('e-7f31c2');
    expect(error.message).not.toContain('stack trace');
  });

  it('flags 401 and 403', async () => {
    fake(() => json(403, {}));
    expect((await failure(request(endpoints.me))).forbidden).toBe(true);
    fake(() => json(401, {}));
    expect((await failure(request(endpoints.me))).unauthenticated).toBe(true);
  });

  it('rejects an answer with the wrong shape at the boundary', async () => {
    fake(() => json(200, { ...me, roles: ['root'] }));
    const error = await failure(request(endpoints.me));
    expect(error.kind).toBe('shape');
    expect(error.message).toContain('$.roles[0]');
  });

  it('never retries: a failing POST is sent exactly once', async () => {
    const calls = fake(() => json(500, { code: 'internal' }));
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
    expect(() => buildUrl('/api/calls/{cid}', {})).toThrow(/Missing path parameter "cid"/);
  });
});
