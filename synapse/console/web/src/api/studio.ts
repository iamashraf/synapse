import type { Endpoint } from './endpoints';
import { arrayOf, bool, droppedOf, field, literal, nullable, num, object, optional, rowsOf, str, type Parser } from './validate';

/** One studio object as GET /api/studio/blocks lists it (synapse/console/studio_api.py). Shared: Workflows, Call flows and Phone numbers read it. */
export const studioSummaryFields = {
  kind: str,
  name: str,
  title: optional(str),
  draftRev: field('draft_rev', nullable(num)),
  latest: nullable(object({ version: str, state: str })),
  test: nullable(object({ version: str, sha256: str })),
  live: nullable(object({ version: str, sha256: str, disabled: bool, regate: bool })),
  gate: nullable(str),
  /** A tool's kind: builtin, http, sql, system or mcp. */
  backend: optional(str),
  /** An MCP tool's capabilities (read, write, execute); assumed when its body predates them. */
  capabilities: optional(arrayOf(str)),
  assumed: field('capabilities_assumed', optional(bool)),
};
const summary = object(studioSummaryFields);
const listOf = object({ items: rowsOf(summary), dropped: field('items', droppedOf(summary)), next: nullable(str) });
const saved = object({ kind: str, name: str, rev: num });
export type StudioSummary = ReturnType<typeof summary>;

/** A studio binding: one line of synapse/flow/lines.py's entrypoints, named by its own `line` (synapse/studio/service.py _binding). */
export interface BindingBody {
  readonly line: string; readonly label: string; readonly number: string | null;
  readonly flow: string; readonly version: string; readonly exposure: 'test_only' | 'public';
}

/** Keys start with "studio", so Workflows' one refresh finds them. Pages hold 25 by default; one fixed larger page. */
export const studioBlocks: Endpoint<'/api/studio/blocks', never, ReturnType<typeof listOf>> =
  { key: 'studioBlocks', method: 'GET', path: '/api/studio/blocks', parse: listOf, search: 'limit=100' };
/** Create (If-None-Match: *) or update (If-Match: "rev") a binding draft. A draft changes nothing live: only the studio gate releases it. */
// saveBindingDraft and saveDraft share the key studioSaveDraft: the key only labels the endpoint, and no code reads it for these two.
export const saveBindingDraft: Endpoint<'/api/studio/blocks/binding/{name}/draft', { readonly body: BindingBody }, ReturnType<typeof saved>> =
  { key: 'studioSaveDraft', method: 'PUT', path: '/api/studio/blocks/binding/{name}/draft', parse: saved };

const studioLine = object({ id: str, label: str, number: nullable(str), flow: str, version: str, testOnly: field('test_only', bool) });
/** The studio lines call-state serves (an active, enabled binding), for the Caller simulator (console studio_api.py callable_lines). */
export const studioLines: Endpoint<'/api/studio/lines', never, { readonly items: readonly (ReturnType<typeof studioLine>)[]; readonly dropped: number }> =
  { key: 'studioLines', method: 'GET', path: '/api/studio/lines', parse: object({ items: rowsOf(studioLine), dropped: field('items', droppedOf(studioLine)) }) };

export type Body = Readonly<Record<string, unknown>>;
const anyObject = object({});
const record: Parser<Body> = (value, path) => {
  anyObject(value, path);
  return value as Body;
};
/** What the definition form is built from (synapse/studio/forms.py). */
const form = object({ schema: record, choices: record, template: record });
export const studioForm: Endpoint<'/api/studio/blocks/{kind}/{name}/schema', never, ReturnType<typeof form>> =
  { key: 'studioForm', method: 'GET', path: '/api/studio/blocks/{kind}/{name}/schema', parse: form };
/** Create (If-None-Match: *) or update (If-Match: "rev") any draft. A draft changes nothing live. */
export const saveDraft: Endpoint<'/api/studio/blocks/{kind}/{name}/draft', { readonly body: Body }, ReturnType<typeof saved>> =
  { key: 'studioSaveDraft', method: 'PUT', path: '/api/studio/blocks/{kind}/{name}/draft', parse: saved };

/** The registered MCP servers and their tools. Shared: the Tools screen lists them and the tool form picks from them. */
const mcpServer = object({ name: str, host: str, reachable: bool, tools: arrayOf(object({ name: str, description: str })) });
export type McpServer = ReturnType<typeof mcpServer>;
const mcpList = object({ status: literal('ok', 'off', 'unreachable'), items: rowsOf(mcpServer) });
export const mcpServers: Endpoint<'/api/mcp/servers', never, ReturnType<typeof mcpList>> =
  { key: 'mcpServers', method: 'GET', path: '/api/mcp/servers', parse: mcpList };
