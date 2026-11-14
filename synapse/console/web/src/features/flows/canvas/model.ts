/** Flow graph to canvas view model. Pure: no xyflow, no React, so it is unit-tested on its own. */
import type { Catalogue, FlowGraph, FlowLayout } from '@/api';
import { stepTypeLabel, type IconName } from '@/ui';

export const NODE_W = 176;
/** From FlowCanvas.css: 2x8 padding + 2x18 title lines + 2 gap + 16 subtitle + 2x2 border. */
export const NODE_H = 74;
/** One layer step. Wide enough that an edge label sits between two nodes instead of under them. */
export const COLUMN_GAP = 320;
const ROW_GAP = 100;
/** A long chain wraps after this many layers, so it never becomes one unreadable row. */
const LAYERS_PER_BAND = 8;
const BAND_GAP = 80;
const MAX_TEXT = 28;

export interface ViewNode {
  readonly id: string;
  readonly type: string;
  /** The first text field of the step if the catalogue lists one, else the step id. */
  readonly label: string;
  /** The step type name. */
  readonly subtitle: string;
  readonly x: number;
  readonly y: number;
}

export interface ViewEdge {
  readonly id: string;
  readonly from: string;
  readonly to: string;
  readonly event: string;
  readonly line?: string;
}

export interface ViewModel {
  readonly nodes: readonly ViewNode[];
  readonly edges: readonly ViewEdge[];
}

export type Positions = Readonly<Record<string, { readonly x: number; readonly y: number }>>;

/** Layered left to right: depth is the BFS distance from `start`; steps start cannot reach go last. Wraps into bands of 8 layers. */
export function autoLayout(graph: FlowGraph): Positions {
  const ids = graph.nodes.map((node) => node.id);
  const known = new Set(ids);
  const depth = new Map<string, number>();
  const order: string[] = [];
  if (known.has(graph.start)) {
    depth.set(graph.start, 0);
    order.push(graph.start);
    // A for-of over an array sees items pushed while it runs, which is the BFS queue.
    for (const current of order) {
      for (const edge of graph.edges) {
        if (edge.from !== current || !known.has(edge.to) || depth.has(edge.to)) continue;
        depth.set(edge.to, (depth.get(current) ?? 0) + 1);
        order.push(edge.to);
      }
    }
  }
  const last = Math.max(-1, ...depth.values()) + 1;
  for (const id of ids) if (!depth.has(id)) { depth.set(id, last); order.push(id); }
  const rows = new Map<number, number>();
  const placed: { id: string; layer: number; row: number }[] = [];
  for (const id of order) {
    const layer = depth.get(id) ?? 0;
    const row = rows.get(layer) ?? 0;
    rows.set(layer, row + 1);
    placed.push({ id, layer, row });
  }
  // Each band is as tall as its tallest layer; the next band starts below it.
  const bandTop: number[] = [0];
  for (const [layer, count] of [...rows].sort((a, b) => a[0] - b[0])) {
    const band = Math.floor(layer / LAYERS_PER_BAND);
    const bottom = (bandTop[band] ?? 0) + count * ROW_GAP;
    bandTop[band + 1] = Math.max(bandTop[band + 1] ?? 0, bottom + BAND_GAP);
  }
  const positions: Record<string, { x: number; y: number }> = {};
  for (const { id, layer, row } of placed) {
    positions[id] = { x: (layer % LAYERS_PER_BAND) * COLUMN_GAP, y: (bandTop[Math.floor(layer / LAYERS_PER_BAND)] ?? 0) + row * ROW_GAP };
  }
  return positions;
}

function truncate(text: string): string {
  return text.length > MAX_TEXT ? `${text.slice(0, MAX_TEXT - 1)}…` : text;
}

/** Only fields the catalogue lists for the step type, and only text or string ones. */
function textOf(node: FlowGraph['nodes'][number], catalogue: Catalogue | undefined): string | undefined {
  const fields = catalogue?.stepTypes.find((t) => t.type === node.type)?.fields ?? [];
  for (const field of fields) {
    if (field.kind !== 'text' && field.kind !== 'string') continue;
    const value = node[field.name];
    if (typeof value === 'string' && value.trim() !== '') return truncate(value.trim());
  }
  return undefined;
}

/** The canvas id of each edge, aligned with graph.edges; null for an edge whose end is not a step. */
export function edgeIds(graph: FlowGraph): (string | null)[] {
  const ids = new Set(graph.nodes.map((node) => node.id));
  const seen = new Map<string, number>();
  return graph.edges.map((edge) => {
    if (!ids.has(edge.from) || !ids.has(edge.to)) return null;
    const base = `${edge.from}:${edge.event}:${edge.to}`;
    const count = seen.get(base) ?? 0;
    seen.set(base, count + 1);
    return count === 0 ? base : `${base}:${String(count)}`;
  });
}

export function toViewModel(graph: FlowGraph, layout: FlowLayout, catalogue?: Catalogue): ViewModel {
  const saved = layout ?? {};
  const fallback = graph.nodes.every((node) => saved[node.id]) ? {} : autoLayout(graph);
  const keys = edgeIds(graph);
  const edges: ViewEdge[] = [];
  graph.edges.forEach((edge, index) => {
    const id = keys[index];
    if (id === null || id === undefined) return;
    edges.push({ id, from: edge.from, to: edge.to, event: edge.event, ...(edge.line === undefined ? {} : { line: edge.line }) });
  });
  return {
    nodes: graph.nodes.map((node) => {
      const at = saved[node.id] ?? fallback[node.id] ?? { x: 0, y: 0 };
      return { id: node.id, type: node.type, label: textOf(node, catalogue) ?? node.id, subtitle: stepTypeLabel(node.type), x: at.x, y: at.y };
    }),
    edges,
  };
}

export type KindGroup = 'entry' | 'neutral' | 'verify' | 'agent' | 'human' | 'tool' | 'guard';

const kinds: Readonly<Record<string, { readonly group: KindGroup; readonly icon: IconName }>> = {
  entry: { group: 'entry', icon: 'phone' },
  say: { group: 'neutral', icon: 'speaker' },
  collect: { group: 'neutral', icon: 'keypad' },
  route: { group: 'neutral', icon: 'branch' },
  condition: { group: 'neutral', icon: 'branch' },
  wait: { group: 'neutral', icon: 'timer' },
  end: { group: 'neutral', icon: 'stop' },
  verify: { group: 'verify', icon: 'mic' },
  confirm: { group: 'verify', icon: 'check' },
  agent: { group: 'agent', icon: 'bot' },
  handoff: { group: 'agent', icon: 'repeat' },
  escalate: { group: 'human', icon: 'headset' },
  action: { group: 'tool', icon: 'card' },
  tool: { group: 'tool', icon: 'card' },
  knowledge: { group: 'tool', icon: 'book' },
  guard: { group: 'guard', icon: 'shield-check' },
};

/** Colour group and icon by step type name; a type the map does not know is neutral. */
export function kindOf(type: string): { readonly group: KindGroup; readonly icon: IconName } {
  return kinds[type] ?? { group: 'neutral', icon: 'flow' };
}

export interface PathStep {
  readonly step: string;
  readonly event: string;
  readonly at: string;
}

/** Steps a call visited, and the edges it took: {step: from, event} followed by an entry for `to`. */
export function pathMarks(edges: readonly ViewEdge[], path: readonly PathStep[]): { readonly nodes: ReadonlySet<string>; readonly edges: ReadonlySet<string> } {
  const taken = new Set<string>();
  path.forEach((entry, index) => {
    const next = path[index + 1];
    if (!next) return;
    const edge = edges.find((e) => e.from === entry.step && e.event === entry.event && e.to === next.step);
    if (edge) taken.add(edge.id);
  });
  return { nodes: new Set(path.map((entry) => entry.step)), edges: taken };
}

export type Direction = 'right' | 'left' | 'up' | 'down';

/** The step arrow-key navigation moves to: right follows the first edge out, left the first edge in, up and down the neighbours in the same layer (same x) by y. */
export function neighbour(model: ViewModel, id: string, direction: Direction): string | undefined {
  if (direction === 'right') return model.edges.find((e) => e.from === id)?.to;
  if (direction === 'left') return model.edges.find((e) => e.to === id)?.from;
  const here = model.nodes.find((n) => n.id === id);
  if (!here) return undefined;
  const layer = model.nodes.filter((n) => n.x === here.x).sort((a, b) => a.y - b.y);
  return layer[layer.findIndex((n) => n.id === id) + (direction === 'up' ? -1 : 1)]?.id;
}

export const FIT = { padding: 0.1, minZoom: 0.6, maxZoom: 1 } as const;

/** Steps to fit when the whole graph cannot be shown at the minimum zoom: the start and what follows it that does fit, so the view opens at the start and the reader pans. Undefined means fit everything. */
export function startWindow(nodes: readonly ViewNode[], start: string, width: number, height: number): string[] | undefined {
  const room = (size: number) => (size * (1 - 2 * FIT.padding)) / FIT.minZoom;
  const left = Math.min(...nodes.map((n) => n.x));
  const top = Math.min(...nodes.map((n) => n.y));
  const right = Math.max(...nodes.map((n) => n.x)) + NODE_W;
  const bottom = Math.max(...nodes.map((n) => n.y)) + NODE_H;
  if (right - left <= room(width) && bottom - top <= room(height)) return undefined;
  const from = nodes.find((n) => n.id === start) ?? { x: left, y: top };
  const shown = nodes.filter((n) => n.x >= from.x && n.y >= from.y && n.x + NODE_W - from.x <= room(width) && n.y + NODE_H - from.y <= room(height));
  return shown.length > 0 ? shown.map((n) => n.id) : undefined;
}
