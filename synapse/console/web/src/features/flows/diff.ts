import type { FlowGraph, FlowNode, JsonValue } from '@/api';

type Edge = FlowGraph['edges'][number];

export interface FieldChange { readonly name: string; readonly from: string; readonly to: string }
export interface GraphDiff {
  readonly start: { readonly from: string; readonly to: string } | null;
  readonly description: boolean;
  readonly added: readonly FlowNode[];
  readonly removed: readonly FlowNode[];
  readonly changed: readonly { readonly id: string; readonly type: string; readonly fields: readonly FieldChange[] }[];
  readonly edgesAdded: readonly Edge[];
  readonly edgesRemoved: readonly Edge[];
}

const show = (value: JsonValue | undefined): string => (value === undefined ? '' : typeof value === 'string' ? value : JSON.stringify(value));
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
    added: b.nodes.filter((n) => !before.has(n.id)),
    removed: a.nodes.filter((n) => !after.has(n.id)),
    changed,
    edgesAdded: b.edges.filter((e) => !oldEdges.has(edgeKey(e))),
    edgesRemoved: a.edges.filter((e) => !newEdges.has(edgeKey(e))),
  };
}

export const isSame = (d: GraphDiff): boolean =>
  d.start === null && !d.description && [d.added, d.removed, d.changed, d.edgesAdded, d.edgesRemoved].every((l) => l.length === 0);
