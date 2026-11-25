import { ApiError } from '../errors';
import type { FixtureLayer } from '../client';
import type { TransportRequest } from '../transport';

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

/** Runs a fixture handler and writes its result, or the status of the ApiError it throws, as the gateway would. */
export async function fixtureReply(make: () => unknown): Promise<Response> {
  try {
    return json(200, await make());
  } catch (e) {
    if (e instanceof ApiError && e.status !== undefined) return json(e.status, { error: { code: e.code ?? 'error', message: e.serverMessage ?? 'Fixture error.', ref: e.ref ?? 'e-fixture' } });
    throw e;
  }
}

export const pathOf = (request: TransportRequest): string => request.url.split('?')[0] ?? '';

/** A layer that answers `method path` with `make`, a regex path with its match handed over. Anything else falls through. */
export function routeLayer(routes: readonly { method: string; path: RegExp; make: (request: TransportRequest, match: RegExpMatchArray) => unknown }[]): FixtureLayer {
  return async (request) => {
    for (const r of routes) {
      const match = pathOf(request).match(r.path);
      if (match && request.method === r.method) return fixtureReply(() => r.make(request, match));
    }
    return undefined;
  };
}
