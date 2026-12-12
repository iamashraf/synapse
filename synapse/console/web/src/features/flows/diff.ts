import type { FlowGraph, FlowNode, JsonValue } from '@/api';
import { attachmentsOf, edgeIds, type DiffMarks } from './canvas';
import { messages } from './messages';

type Edge = FlowGraph['edges'][number];

export interface FieldChange { readonly name: string; readonly from: string; readonly to: string }
export interface GraphDiff {
  readonly start: { readonly from: string; readonly to: string } | null;
  readonly description: boolean;
  /** The flow's declared data (schema 2 `state`) differs. */
  readonly state: boolean;
  readonly added: readonly FlowNode[];
  readonly removed: readonly FlowNode[];
  readonly changed: readonly { readonly id: string; readonly type: string; readonly fields: readonly FieldChange[] }[];
  readonly edgesAdded: readonly Edge[];
  readonly edgesRemoved: readonly Edge[];
}

const show = (value: JsonValue | undefined): string => (value === undefined ? '' : typeof value === 'string' ? value : JSON.stringify(value, (_k, v: unknown) => (v !== null && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))) : v)));
const edgeKey = (e: Edge) => JSON.stringify([e.from, e.event, e.to, e.line ?? null]);

/** What changed from `a` to `b`: steps by id, connections by from, event, to and line. Canvas positions are not compared. */
export function diffGraphs(a: FlowGraph, b: FlowGraph): GraphDiff {
  const before = new Map(a.nodes.map((n) => [n.id, n]));
  const after = new Map(b.nodes.map((n) => [n.id, n]));
  const changed: GraphDiff['changed'][number][] = [];
  for (const [id, next] of after) {
    const prev = before.get(id);
    if (prev === undefined) continue;
    const names = [...new Set([...Object.keys(prev), ...Object.keys(next)])].filter((k) => k !== 'id');
    const fields = names
      .filter((k) => show(prev[k]) !== show(next[k]))
      .map((name) => ({ name, from: show(prev[name]), to: show(next[name]) }));
    if (fields.length > 0) changed.push({ id, type: next.type, fields });
  }
  const oldEdges = new Set(a.edges.map(edgeKey));
  const newEdges = new Set(b.edges.map(edgeKey));
  return {
    start: a.start === b.start ? null : { from: a.start, to: b.start },
    description: a.description !== b.description,
    state: show(a.state) !== show(b.state),
    added: b.nodes.filter((n) => !before.has(n.id)),
    removed: a.nodes.filter((n) => !after.has(n.id)),
    changed,
    edgesAdded: b.edges.filter((e) => !oldEdges.has(edgeKey(e))),
    edgesRemoved: a.edges.filter((e) => !newEdges.has(edgeKey(e))),
  };
}

export const isSame = (d: GraphDiff): boolean =>
  d.start === null && !d.description && !d.state && [d.added, d.removed, d.changed, d.edgesAdded, d.edgesRemoved].every((l) => l.length === 0);

const names = (value: unknown): string[] => (Array.isArray(value) ? value.filter((t): t is string => typeof t === 'string') : []);

/**
 * `diffGraphs` as marks for the canvas, and the graph to draw them on: `b` plus the steps and connections only `a` has.
 * A changed step also keeps the tools only `a` had, so a removed tool still shows as a circle.
 */
export function diffMarks(a: FlowGraph, b: FlowGraph): { readonly marks: DiffMarks; readonly merged: FlowGraph } {
  const d = diffGraphs(a, b);
  const before = new Map(a.nodes.map((n) => [n.id, n]));
  const nodes = b.nodes.map((n) => {
    const gone = names(before.get(n.id)?.['tools']).filter((t) => !names(n['tools']).includes(t));
    return gone.length > 0 ? { ...n, tools: [...names(n['tools']), ...gone] } : n;
  });
  const merged: FlowGraph = { ...b, nodes: [...nodes, ...d.removed], edges: [...b.edges, ...d.edgesRemoved] };
  const added = new Set(d.edgesAdded.map(edgeKey));
  const edges: Record<string, 'added' | 'removed'> = {};
  const ids = edgeIds(merged);
  merged.edges.forEach((e, i) => {
    const id = ids[i];
    if (id === null || id === undefined) return;
    if (i >= b.edges.length) edges[id] = 'removed';
    else if (added.has(edgeKey(e))) edges[id] = 'added';
  });
  const had = new Set(Object.values(attachmentsOf(a, undefined)).flat().map((x) => x.id));
  const has = new Set(Object.values(attachmentsOf(b, undefined)).flat().map((x) => x.id));
  const attachments: Record<string, 'added' | 'removed'> = {};
  for (const id of has) if (!had.has(id)) attachments[id] = 'added';
  for (const id of had) if (!has.has(id)) attachments[id] = 'removed';
  const stepNodes: Record<string, 'added' | 'changed' | 'removed'> = {};
  for (const c of d.changed) stepNodes[c.id] = 'changed';
  for (const n of d.added) stepNodes[n.id] = 'added';
  for (const n of d.removed) stepNodes[n.id] = 'removed';
  return { marks: { nodes: stepNodes, edges, attachments }, merged };
}

/** What a list field gained and lost, when both values are JSON arrays of strings; otherwise null (show it as text). */
export function listChange(from: string, to: string): { readonly added: readonly string[]; readonly removed: readonly string[]; readonly kept: readonly string[] } | null {
  const parse = (text: string): string[] | null => {
    try {
      const value: unknown = JSON.parse(text);
      return Array.isArray(value) && value.every((t) => typeof t === 'string') ? value : null;
    } catch {
      return null;
    }
  };
  const [x, y] = [parse(from), parse(to)];
  if (x === null || y === null) return null;
  return { added: y.filter((t) => !x.includes(t)), removed: x.filter((t) => !y.includes(t)), kept: y.filter((t) => x.includes(t)) };
}

/** One line for the publish dialog: how many steps were added, changed and removed, with their ids. */
export function impactSummary(d: GraphDiff): string {
  const m = messages.diff.impact;
  const ids = (list: readonly { readonly id: string }[]) => list.map((n) => n.id).join(', ');
  const found = [['added', d.added], ['changed', d.changed], ['removed', d.removed]] as const;
  // The first part names the unit: "1 step added", then "1 changed".
  const parts = found.filter(([, list]) => list.length > 0).map(([word, list], i) => m.part(list.length, word, ids(list), i === 0));
  if (parts.length > 0) return `${parts.join(', ')}.`;
  // Nothing in the steps: say what else changed, if anything.
  const c = messages.diff.count;
  const rest = [d.edgesAdded.length > 0 && c.edgesAdded(d.edgesAdded.length), d.edgesRemoved.length > 0 && c.edgesRemoved(d.edgesRemoved.length), d.start !== null && c.start, d.description && c.description, d.state && c.state].filter((p): p is string => p !== false);
  return rest.length === 0 ? m.none : `${m.noSteps} ${rest.join(', ')}.`;
}
