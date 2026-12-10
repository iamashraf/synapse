import { useQuery } from '@tanstack/react-query';
import { addFixtureLayer, apiQuery, arrayOf, bool, droppedOf, field, literal, nullable, num, object, rowsOf, str, type Endpoint, type Parser, type Scenario } from '@/api';

export const STATES = ['draft', 'approved', 'canary', 'active'] as const;
export type ToolState = (typeof STATES)[number];

const tool = object({
  name: str, title: str, connector: nullable(str), state: literal(...STATES), builtin: bool,
  kind: nullable(str), side_effect: nullable(str), breaker: nullable(str),
});
const connector = object({ id: str, host: str, port: num });
const mcpTool = object({ name: str, description: str });
const mcpServer = object({ name: str, host: str, reachable: bool, tools: arrayOf(mcpTool) });
const mcpList = object({ status: literal('ok', 'off', 'unreachable'), items: rowsOf(mcpServer) });
export type McpServer = ReturnType<typeof mcpServer>;
const reason = object({ code: str, subject: str, line: str });
export type Tool = ReturnType<typeof tool>;
export type Connector = ReturnType<typeof connector>;
export type GroundResult = ReturnType<typeof ground>;
const ground = object({ ok: bool, reasons: arrayOf(reason) });
const moved = object({ name: str, state: literal(...STATES) });
const nothing = object({});
const canarySetting = object({ share: num, calls: arrayOf(str) });
export type CanarySetting = ReturnType<typeof canarySetting>;
/** actor is a user id, a service name or null. A row has no free-text field: only these five reach the page. */
const actor: Parser<string> = (v, p) => (v === null ? '' : typeof v === 'number' ? String(v) : str(v, p));
const auditRow = object({ ts: str, actor, action: str, outcome: str, reason: nullable(str) });
export type AuditRow = ReturnType<typeof auditRow>;
const auditPage = object({ items: arrayOf(auditRow) });

type Ep<P extends string, B, R> = Endpoint<P, B, R>;
const get = <P extends string, R>(key: string, path: P, parse: (v: unknown, p?: string) => R): Ep<P, never, R> => ({ key, method: 'GET', path, parse });
const put = <P extends string, B, R>(key: string, path: P, parse: (v: unknown, p?: string) => R): Ep<P, B, R> => ({ key, method: 'PUT', path, parse });
const post = <P extends string, B, R>(key: string, path: P, parse: (v: unknown, p?: string) => R): Ep<P, B, R> => ({ key, method: 'POST', path, parse });

export const toolsEndpoints = {
  tools: get('tools', '/api/tools', object({ items: rowsOf(tool), dropped: field('items', droppedOf(tool)) })),
  connectors: get('connectors', '/api/connectors', object({ items: rowsOf(connector), dropped: field('items', droppedOf(connector)) })),
  mcpServers: get('mcpServers', '/api/mcp/servers', mcpList),
  approve: post<'/api/tools/{name}/approve', never, ReturnType<typeof moved>>('toolApprove', '/api/tools/{name}/approve', moved),
  canary: post<'/api/tools/{name}/canary', never, ReturnType<typeof moved>>('toolCanary', '/api/tools/{name}/canary', moved),
  activate: post<'/api/tools/{name}/activate', never, ReturnType<typeof moved>>('toolActivate', '/api/tools/{name}/activate', moved),
  canaryGet: get('toolCanaryGet', '/api/tools/{name}/canary', canarySetting),
  canarySet: put<'/api/tools/{name}/canary', { share: number; calls: string[] }, CanarySetting>('toolCanarySet', '/api/tools/{name}/canary', canarySetting),
  audit: get('toolAudit', '/api/tools/{name}/audit', auditPage),
  groundCheck: post<'/api/ground-check', { kind: 'tool' | 'agent'; name: string; connector?: string; tools: string[]; policy_text: string }, GroundResult>('groundCheck', '/api/ground-check', ground),
  addConnector: post<'/api/connectors', { id: string; host: string; port: number }, ReturnType<typeof nothing>>('addConnector', '/api/connectors', nothing),
} as const;

if (import.meta.env.VITE_FIXTURES === '1') addFixtureLayer(async (r) => (await import('./fixtureApi')).toolsLayer(r));

/** `scenario` only does anything in fixture mode. */
export function useTools(scenario?: Scenario) {
  return useQuery({ ...apiQuery(toolsEndpoints.tools, scenario === undefined ? {} : { scenario }), ...(scenario === undefined ? {} : { retry: false }) });
}
export const useConnectors = () => useQuery(apiQuery(toolsEndpoints.connectors));
export const useMcpServers = () => useQuery(apiQuery(toolsEndpoints.mcpServers));
export const toolsKey =() => apiQuery(toolsEndpoints.tools).queryKey;
export const canaryKey = (name: string) => apiQuery(toolsEndpoints.canaryGet, { params: { name } }).queryKey;
export const useCanary = (name: string) => useQuery(apiQuery(toolsEndpoints.canaryGet, { params: { name } }));
export const useAudit = (name: string) => useQuery(apiQuery(toolsEndpoints.audit, { params: { name } }));
