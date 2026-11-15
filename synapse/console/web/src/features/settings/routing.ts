import { ShapeError, nullable, num, object, str, type Endpoint, type Parser } from '@/api';

export type RoutingMode = 0 | 1 | 2;

const mode: Parser<RoutingMode> = (value, path = '$') => {
  const n = num(value, path);
  if (n === 0 || n === 1 || n === 2) return n;
  throw new ShapeError(path, '0, 1 or 2');
};
const parseRouting = object({ mode, version: num, changed_by: nullable(str), changed_at: nullable(num) });

/** What GET and PUT return: the mode, the version to send back, and who changed it last and when (epoch seconds; null until the first change). */
export interface RoutingState {
  readonly mode: RoutingMode;
  readonly version: number;
  readonly changed_by: string | null;
  readonly changed_at: number | null;
}

/** A local copy, like changePasswordEndpoint: api/endpoints.ts is shared. The PUT carries the version read; a stale one is a 409. */
export const routingGet: Endpoint<'/api/routing/mode', never, RoutingState> = { key: 'routingGet', method: 'GET', path: '/api/routing/mode', parse: parseRouting };
export const routingPut: Endpoint<'/api/routing/mode', { readonly mode: RoutingMode; readonly version: number }, RoutingState> = { key: 'routingPut', method: 'PUT', path: '/api/routing/mode', parse: parseRouting };

export const modes: readonly RoutingMode[] = [0, 1, 2];
