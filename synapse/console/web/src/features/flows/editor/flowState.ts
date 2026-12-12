/** Flow state (schema 2): the typed keys, `set`, `when` and call carry. Pure rules and graph edits, no React. */
import type { FlowGraph, JsonValue } from '@/api';
import { messages } from '../messages';

type Node = FlowGraph['nodes'][number];
export type StateType = 'bool' | 'int' | 'str' | 'enum';
export type Reducer = 'last' | 'add' | 'latch';
export type StateValue = boolean | number | string;
export interface StateVar {
  readonly type: StateType;
  readonly values?: readonly string[];
  readonly default: StateValue;
  readonly reducer: Reducer;
}
export interface Route { readonly key: string; readonly eq?: StateValue; readonly to: string }

// The server's rules, synapse/flow/model.py: MAX_STATE_KEYS, MAX_ROUTES, SYSTEM_KEYS, STATE_KEY, EVENT_ID, LABEL_ID.
export const MAX_STATE_KEYS = 16;
export const MAX_ROUTES = 8;
export const MAX_VALUES = 16;
export const SYSTEM_KEYS: readonly string[] = ['connector_calls', 'ended', 'ended_reason', 'event', 'fault', 'faults', 'guard_escalated', 'guard_locked', 'phase', 'seq', 'step', 'tier', 'verified'];
const KEY = /^[a-z][a-z0-9]*(_[a-z0-9]+)*$/;
const KEY_MAX = 32;
const ID = /^[a-z][a-z0-9_]{0,47}$/;
const LABEL = /^[a-z][a-z0-9_]{0,31}$/;
export const TYPES: readonly StateType[] = ['bool', 'int', 'str', 'enum'];
export const REDUCERS: readonly Reducer[] = ['last', 'add', 'latch'];

const r = messages.editor.flowState.rules;

const isRecord = (v: unknown): v is Readonly<Record<string, JsonValue>> => typeof v === 'object' && v !== null && !Array.isArray(v);

/** True when the graph uses a schema-2 field (state, set, when or a call step): only the graph engine runs it. */
export const graphOnly = (graph: FlowGraph): boolean =>
  graph.state !== undefined || graph.nodes.some((n) => n.type === 'call' || n['set'] !== undefined || n['when'] !== undefined);

/** The declared keys in order. A malformed entry is skipped here; the server check reports it. */
export function stateOf(graph: FlowGraph): Readonly<Record<string, StateVar>> {
  const out: Record<string, StateVar> = {};
  for (const [name, raw] of Object.entries(graph.state ?? {})) {
    if (!isRecord(raw) || typeof raw['type'] !== 'string' || !(TYPES as readonly string[]).includes(raw['type'])) continue;
    const values = Array.isArray(raw['values']) ? raw['values'].filter((v): v is string => typeof v === 'string') : undefined;
    const value = raw['default'];
    const reducer = typeof raw['reducer'] === 'string' && (REDUCERS as readonly string[]).includes(raw['reducer']) ? (raw['reducer'] as Reducer) : 'last';
    out[name] = { type: raw['type'] as StateType, ...(values ? { values } : {}), default: typeof value === 'boolean' || typeof value === 'number' || typeof value === 'string' ? value : '', reducer };
  }
  return out;
}

/** Why a key name cannot be used, or null. Same rules as the server, checked before it. */
export function nameProblem(name: string, taken: ReadonlySet<string>): string | null {
  if (name === '') return r.empty;
  if (SYSTEM_KEYS.includes(name)) return r.reserved(name);
  if (name.length > KEY_MAX) return r.length(name.length);
  if (!KEY.test(name)) return r.pattern;
  return taken.has(name) ? r.taken(name) : null;
}

/** Strict: `true` is not a number, a string is an id, an enum value is one of the list. */
export function fits(v: StateVar, value: unknown): boolean {
  switch (v.type) {
    case 'bool': return typeof value === 'boolean';
    case 'int': return typeof value === 'number' && Number.isInteger(value);
    case 'str': return typeof value === 'string' && ID.test(value);
    case 'enum': return typeof value === 'string' && (v.values ?? []).includes(value);
  }
}

export const labelOk = (value: string) => LABEL.test(value);

export const reducerFits = (type: StateType, reducer: Reducer) => reducer === 'last' || (reducer === 'add' ? type === 'int' : type === 'bool');

/** A key changed to `type`: the type's empty value, values only for a list, and a reducer that still fits. */
export function retype(v: StateVar, type: StateType): StateVar {
  const empty: StateValue = type === 'bool' ? false : type === 'int' ? 0 : '';
  return { type, ...(type === 'enum' ? { values: [] } : {}), default: empty, reducer: reducerFits(type, v.reducer) ? v.reducer : 'last' };
}

/** The stored form: values only for a list, every field in the server's order. */
const toJson = (v: StateVar): JsonValue => ({ type: v.type, ...(v.type === 'enum' ? { values: [...(v.values ?? [])] } : {}), default: v.default, reducer: v.reducer });

export interface KeyUse { readonly kind: 'set' | 'when' | 'carry'; readonly step: string; readonly event?: string; readonly flow?: string; readonly path: string }

/** A malformed entry is skipped here, as `stateOf` does: the server check reports it, and the editor must still open so it can be fixed. */
export const setsOf = (node: Node): Readonly<Record<string, Readonly<Record<string, StateValue>>>> =>
  Object.fromEntries(Object.entries(isRecord(node['set']) ? node['set'] : {}).filter(([, writes]) => isRecord(writes))) as Record<string, Record<string, StateValue>>;
export const routesOf = (node: Node): Readonly<Record<string, readonly Route[]>> =>
  Object.fromEntries(Object.entries(isRecord(node['when']) ? node['when'] : {}).filter(([, list]) => Array.isArray(list) && list.every((r) => isRecord(r) && typeof r['key'] === 'string' && typeof r['to'] === 'string'))) as unknown as Record<string, readonly Route[]>;
export const carryOf = (node: Node): readonly string[] => (Array.isArray(node['carry']) ? node['carry'].filter((k): k is string => typeof k === 'string') : []);

/** Every place a key is read or written, with the server's issue path for it. */
export function keyUses(graph: FlowGraph, key: string): readonly KeyUse[] {
  const out: KeyUse[] = [];
  for (const node of graph.nodes) {
    for (const [event, writes] of Object.entries(setsOf(node))) if (key in writes) out.push({ kind: 'set', step: node.id, event, path: `steps.${node.id}.set.${event}.${key}` });
    for (const [event, routes] of Object.entries(routesOf(node))) routes.forEach((route, n) => { if (route.key === key) out.push({ kind: 'when', step: node.id, event, path: `steps.${node.id}.when.${event}.${String(n)}.key` }); });
    carryOf(node).forEach((k, n) => { if (k === key) out.push({ kind: 'carry', step: node.id, flow: typeof node['flow'] === 'string' ? node['flow'] : '', path: `steps.${node.id}.carry.${String(n)}` }); });
  }
  return out;
}

/** The node with a field replaced, or removed when `value` is null. Keeps every other key where it was. */
function withField(node: Node, name: string, value: JsonValue | null): Node {
  if (value === null) {
    const { [name]: _gone, ...rest } = node;
    return { ...rest, id: node.id, type: node.type };
  }
  return { ...node, [name]: value };
}

/** Declare `name` (from null) or replace `from`. A rename carries every use along, in place. */
export function putKey(graph: FlowGraph, from: string | null, name: string, v: StateVar): FlowGraph {
  const state = graph.state ?? {};
  const entries = from !== null && from in state ? Object.entries(state).map(([k, old]) => (k === from ? [name, toJson(v)] as const : [k, old] as const)) : [...Object.entries(state), [name, toJson(v)] as const];
  const next = { ...graph, state: Object.fromEntries(entries) };
  if (from === null || from === name) return next;
  const rename = (k: string) => (k === from ? name : k);
  return {
    ...next,
    nodes: graph.nodes.map((node) => {
      let out = node;
      const sets = setsOf(node);
      if (Object.keys(sets).length > 0) out = withField(out, 'set', Object.fromEntries(Object.entries(sets).map(([e, w]) => [e, Object.fromEntries(Object.entries(w).map(([k, val]) => [rename(k), val]))])));
      const routes = routesOf(node);
      if (Object.keys(routes).length > 0) out = withField(out, 'when', Object.fromEntries(Object.entries(routes).map(([e, list]) => [e, list.map((rt) => ({ ...rt, key: rename(rt.key) }))])));
      if (node['carry'] !== undefined) out = withField(out, 'carry', carryOf(node).map(rename));
      return out;
    }),
  };
}

/** Remove a key. Its uses stay and become problems; the last key takes the state block with it. */
export function dropKey(graph: FlowGraph, name: string): FlowGraph {
  const { [name]: _gone, ...rest } = graph.state ?? {};
  if (Object.keys(rest).length > 0) return { ...graph, state: rest };
  const { state: _state, ...plain } = graph;
  return plain;
}

/** The `updateNode` patch that sets `writes` for one event; null clears a container left empty. */
export function setPatch(node: Node, event: string, writes: Readonly<Record<string, StateValue>>): Readonly<Record<string, JsonValue>> {
  const { [event]: _old, ...others } = setsOf(node);
  const next = Object.keys(writes).length > 0 ? { ...setsOf(node), [event]: writes } : others;
  return { set: Object.keys(next).length > 0 ? next : null };
}

/** The `updateNode` patch that sets the routes of one event, in order; null clears a container left empty. */
export function routesPatch(node: Node, event: string, routes: readonly Route[]): Readonly<Record<string, JsonValue>> {
  const { [event]: _old, ...others } = routesOf(node);
  const next = routes.length > 0 ? { ...routesOf(node), [event]: routes } : others;
  return { when: Object.keys(next).length > 0 ? (next as unknown as JsonValue) : null };
}

/** An event of `step` was renamed (to) or its connection deleted (null): its set and routes follow. */
export function moveEvent(graph: FlowGraph, step: string, from: string, to: string | null): FlowGraph {
  return {
    ...graph,
    nodes: graph.nodes.map((node) => {
      if (node.id !== step) return node;
      let out = node;
      for (const field of ['set', 'when'] as const) {
        const table = field === 'set' ? setsOf(out) : routesOf(out);
        if (!(from in table)) continue;
        const entries = Object.entries(table).flatMap(([e, v]) => (e !== from ? [[e, v] as const] : to === null ? [] : [[to, v] as const]));
        out = withField(out, field, entries.length > 0 ? (Object.fromEntries(entries)) : null);
      }
      return out;
    }),
  };
}

/** A step was deleted: routes that went to it go too, as its edges do. */
export function dropRoutesTo(graph: FlowGraph, target: string): FlowGraph {
  return {
    ...graph,
    nodes: graph.nodes.map((node) => {
      const routes = routesOf(node);
      if (!Object.values(routes).some((list) => list.some((rt) => rt.to === target))) return node;
      const entries = Object.entries(routes).flatMap(([e, list]) => { const kept = list.filter((rt) => rt.to !== target); return kept.length > 0 ? [[e, kept] as const] : []; });
      return withField(node, 'when', entries.length > 0 ? (Object.fromEntries(entries) as unknown as JsonValue) : null);
    }),
  };
}

/** Schema follows the fields: 2 from the first typed field, 1 again once the last one goes. An unrelated edit leaves it. */
export function withSchema(prev: FlowGraph, next: FlowGraph): FlowGraph {
  const was = graphOnly(prev);
  const now = graphOnly(next);
  if (now && next.schema !== 2) return { ...next, schema: 2 };
  if (was && !now && next.schema !== 1) return { ...next, schema: 1 };
  return next;
}
