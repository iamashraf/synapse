import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, arrayOf, bool, literal, nullable, num, object, str, type Endpoint, type Scenario } from '@/api';

export const STATES = ['draft', 'approved', 'canary', 'active'] as const;
export type ToolState = (typeof STATES)[number];

const tool = object({ name: str, title: str, connector: nullable(str), state: literal(...STATES), builtin: bool });
const connector = object({ id: str, host: str, port: num });
const reason = object({ code: str, subject: str, line: str });
export type Tool = ReturnType<typeof tool>;
export type Connector = ReturnType<typeof connector>;
export type GroundResult = ReturnType<typeof ground>;
const ground = object({ ok: bool, reasons: arrayOf(reason) });
const moved = object({ name: str, state: literal(...STATES) });
const nothing = object({});

type Ep<P extends string, B, R> = Endpoint<P, B, R>;
const get = <P extends string, R>(key: string, path: P, parse: (v: unknown, p?: string) => R): Ep<P, never, R> => ({ key, method: 'GET', path, parse });
const post = <P extends string, B, R>(key: string, path: P, parse: (v: unknown, p?: string) => R): Ep<P, B, R> => ({ key, method: 'POST', path, parse });

/** Defined here because src/api/endpoints.ts is shared with other pages. Keys are unique to this feature. */
export const toolsEndpoints = {
  tools: get('tools', '/api/tools', object({ items: arrayOf(tool) })),
  connectors: get('connectors', '/api/connectors', object({ items: arrayOf(connector) })),
  approve: post<'/api/tools/{name}/approve', never, ReturnType<typeof moved>>('toolApprove', '/api/tools/{name}/approve', moved),
  canary: post<'/api/tools/{name}/canary', never, ReturnType<typeof moved>>('toolCanary', '/api/tools/{name}/canary', moved),
  activate: post<'/api/tools/{name}/activate', never, ReturnType<typeof moved>>('toolActivate', '/api/tools/{name}/activate', moved),
  groundCheck: post<'/api/ground-check', { kind: 'tool' | 'agent'; name: string; connector?: string; tools: string[]; policy_text: string }, GroundResult>('groundCheck', '/api/ground-check', ground),
  addConnector: post<'/api/connectors', { id: string; host: string; port: number }, ReturnType<typeof nothing>>('addConnector', '/api/connectors', nothing),
} as const;

// The check is spelled out so a normal build drops the fixture import (scripts/check-dist.mjs).
if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).toolsLayer(r));

/** `scenario` only does anything in fixture mode. */
export function useTools(scenario?: Scenario) {
  return useQuery({ ...apiQuery(toolsEndpoints.tools, scenario === undefined ? {} : { scenario }), ...(scenario === undefined ? {} : { retry: false }) });
}
export const useConnectors = () => useQuery(apiQuery(toolsEndpoints.connectors));
export const toolsKey = () => apiQuery(toolsEndpoints.tools).queryKey;
