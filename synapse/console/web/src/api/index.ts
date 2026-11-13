/** The public surface of api/. */
export { request, setCsrfToken, setTransport, buildUrl, type RequestOptions } from './client';
export { apiQuery, createQueryClient } from './query';
export { endpoints, foundationRoutes, routeCatalogue, type Endpoint, type Method, type PathParams } from './endpoints';
export { ApiError, isApiError, type ApiErrorKind } from './errors';
export { fixtureMode } from './mode';
export { parseCall } from './schemas';
export { arrayOf, bool, literal, num, object, optional, str, ShapeError, type Parser } from './validate';
export type { Scenario, Transport, TransportRequest } from './transport';
export type {
  CallList,
  CallSummary,
  Handler,
  Me,
  MyStats,
  NavEntry,
  Permission,
  Presence,
  QueueList,
  Role,
  Team,
} from './types';
