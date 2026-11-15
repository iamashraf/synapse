import { ShapeError, num, object, type Endpoint, type Parser } from '@/api';

export type RoutingMode = 0 | 1 | 2;

const mode: Parser<RoutingMode> = (value, path = '$') => {
  const n = num(value, path);
  if (n === 0 || n === 1 || n === 2) return n;
  throw new ShapeError(path, '0, 1 or 2');
};
const parseRouting = object({ mode });

/** A local copy, like changePasswordEndpoint: api/endpoints.ts is shared. GET and PUT return `{ mode }` only: no who or when. */
export const routingGet: Endpoint<'/api/routing/mode', never, { readonly mode: RoutingMode }> = { key: 'routingGet', method: 'GET', path: '/api/routing/mode', parse: parseRouting };
export const routingPut: Endpoint<'/api/routing/mode', { readonly mode: RoutingMode }, { readonly mode: RoutingMode }> = { key: 'routingPut', method: 'PUT', path: '/api/routing/mode', parse: parseRouting };

export const modes: readonly RoutingMode[] = [0, 1, 2];
