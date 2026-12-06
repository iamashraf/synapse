/** Server issues in plain words: a sentence per code built from the path and the graph, the path as words, and where Go to field lands. */
import type { FlowGraph, FlowIssue } from '@/api';
import { messages } from '../messages';
import { carryOf, routesOf, setsOf, stateOf, type StateValue, type StateVar } from './flowState';
import type { InspectorTab } from './Inspector';

const t = messages.editor.issueText;
const w = messages.editor.fieldWords;
const typeWord = (v: StateVar) => messages.editor.flowState.types[v.type].toLowerCase();
const shown = (value: StateValue | undefined) => (value === undefined || value === true ? t.yes : value === false ? t.no : String(value));
// Flow ids as synapse/flow/model.py FLOW_ID: the only thing read out of a server message, and only for the call chain.
const FLOW_ID = /^[a-z][a-z0-9_]{0,31}$/;

/** The flow ids of a call chain in `calls go round in a circle: a, b, a` or `calls go 4 flows deep (a, b, c); …`; '' when the text is not in that shape. */
function chainOf(message: string): string {
  const list = /circle: (.+)$/.exec(message)?.[1] ?? /deep \(([^)]+)\)/.exec(message)?.[1];
  const ids = list?.split(', ') ?? [];
  return ids.length > 1 && ids.every((id) => FLOW_ID.test(id)) ? ids.join(', ') : '';
}

/** An issue as the canvas, the inspector and Problems hold it: code and path when the server sent them. */
export type PathIssue = Pick<FlowIssue, 'severity' | 'message'> & { readonly code?: string | undefined; readonly path?: string | undefined };

/** The plain sentence for an issue. A code with no sentence here keeps the server's text, as every v1 code does today. */
export function issueSentence(issue: PathIssue, graph: FlowGraph): string {
  const parts = issue.path?.split('.') ?? [];
  const state = stateOf(graph);
  const node = parts[0] === 'steps' ? graph.nodes.find((n) => n.id === parts[1]) : undefined;
  const step = parts[1] ?? '';
  const event = parts[3] ?? '';
  const route = node && parts[2] === 'when' ? routesOf(node)[event]?.[Number(parts[4])] : undefined;
  /** The key a step path names: a set key, a route's key or a carried key. */
  const key = parts[2] === 'set' ? parts[4] : parts[2] === 'carry' && node ? carryOf(node)[Number(parts[3])] : route?.key;
  const flow = node && typeof node['flow'] === 'string' ? node['flow'] : '';
  const declared = key === undefined ? undefined : state[key];
  switch (issue.code) {
    case 'state_key_reserved':
      return messages.editor.flowState.rules.reserved(parts[1] ?? '');
    case 'state_default_wrong': {
      const v = state[step];
      if (!v) break;
      return v.type === 'enum' ? t.defaultWrong.enum(v.values ?? []) : t.defaultWrong[v.type];
    }
    case 'state_values_wrong': {
      const v = state[step];
      if (!v) break;
      if (v.type !== 'enum') return t.valuesNotList(step);
      const twice = (v.values ?? []).find((x, i, all) => all.indexOf(x) !== i);
      return twice === undefined ? t.valuesFew : messages.editor.flowState.value.twice(twice);
    }
    case 'state_reducer_wrong':
      return state[step]?.reducer === 'add' ? t.reducerAdd : t.reducerLatch;
    case 'state_key_undeclared':
      if (key === undefined) break;
      return parts[2] === 'set' ? t.undeclared.set(step, key) : parts[2] === 'carry' ? t.undeclared.carry(step, key) : t.undeclared.when(step, key);
    case 'state_value_wrong': {
      if (key === undefined || !declared || !node) break;
      const value = parts[2] === 'set' ? setsOf(node)[event]?.[key] : route?.eq;
      if (declared.type === 'enum') return t.valueWrong.enum(key, String(value), declared.values ?? []);
      return t.valueWrong[declared.type](key);
    }
    case 'set_no_edge':
    case 'when_no_edge':
      return t.noEdge(step, event);
    case 'when_not_bool':
      if (key === undefined || !declared) break;
      return t.notBool(key, typeWord(declared));
    case 'when_duplicate': {
      if (!node || !route) break;
      const n = Number(parts[4]);
      const first = (routesOf(node)[event] ?? []).findIndex((o, i) => i < n && o.key === route.key && o.eq === route.eq);
      return first < 0 ? t.duplicateAny : t.duplicate(first + 1, route.key, shown(route.eq));
    }
    case 'target_missing':
      if (!route) break;
      return t.routeTarget(route.to);
    case 'call_unknown_flow':
      return t.unknownFlow(flow);
    case 'call_carry_wrong':
      if (key === undefined || !declared) break;
      return t.carryWrong(flow, key, messages.editor.call.kind(declared.type, declared.values ?? []));
    case 'call_cycle':
      return t.cycle(chainOf(issue.message));
    case 'call_too_deep':
      return t.tooDeep(chainOf(issue.message));
    case 'schema_2_required':
      return t.schema2;
    case 'compile_failed':
      return t.compileFailed;
  }
  return issue.message;
}

/** A server path as the words of the screen that holds it. Empty for a whole-flow path. */
export function pathWords(path: string): readonly string[] {
  const parts = path.split('.');
  if (parts[0] === 'state' && parts[1] !== undefined) return [w.state, parts[1], ...(parts[2] === undefined ? [] : [w.fields[parts[2]] ?? parts[2]])];
  if (parts[0] !== 'steps' || parts[1] === undefined) return [];
  const [, step, field, event, n, leaf] = parts;
  if (field === 'set') return [step, w.connections, ...(event === undefined ? [] : [event]), ...(n === undefined ? [] : [w.set, n])];
  if (field === 'when') return [step, w.connections, ...(event === undefined ? [] : [event]), ...(n === undefined ? [] : [w.route(Number(n) + 1)]), ...(leaf === undefined ? [] : [w.fields[leaf] ?? leaf])];
  if (field === 'carry') return [step, w.parameters, w.carry];
  if (field === 'flow') return [step, w.parameters, w.flow];
  return field === undefined ? [step] : [step, w.parameters, field];
}

export type FieldTarget = { readonly kind: 'state'; readonly key: string } | { readonly kind: 'step'; readonly step: string; readonly tab: InspectorTab };

/** Where Go to field goes for a path: a key in Flow state, or a step on the tab that holds the field. Null for the whole flow. */
export function locate(path: string | undefined): FieldTarget | null {
  const parts = path?.split('.') ?? [];
  if (parts[0] === 'state' && parts[1] !== undefined) return { kind: 'state', key: parts[1] };
  if (parts[0] !== 'steps' || parts[1] === undefined) return null;
  return { kind: 'step', step: parts[1], tab: parts[2] === 'set' || parts[2] === 'when' ? 'connections' : 'parameters' };
}
