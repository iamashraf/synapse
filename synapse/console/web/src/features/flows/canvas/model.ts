/** Flow graph to canvas view model. Pure: no xyflow, no React, so it is unit-tested on its own. */
import type { Catalogue, FlowGraph, FlowLayout } from '@/api';
import { stepTypeLabel, type IconName } from '@/ui';
import { edgeIds, summaryOf } from './bundles';
import { FIT_MIN, NODE_H, NODE_W, type Positions } from './constants';
import { layoutFlow } from './layout';

// The layout and routing pieces moved out of this file; they stay importable from here.
export * from './bundles';
export * from './constants';
export * from './layout';
export * from './plan';


export interface ViewNode {
  readonly id: string;
  readonly type: string;
  /** The step id: the card title, as on the chips and stubs. */
  readonly label: string;
  /** The step type name. */
  readonly subtitle: string;
  /** The card's one summary line. */
  readonly summary: string;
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

export type DiffMark = 'added' | 'changed' | 'removed';
/** What the Changes view marks on the canvas: steps, connections (by edgeIds of the merged graph) and attachments (by Attachment.id). */
export interface DiffMarks {
  readonly nodes: Readonly<Record<string, DiffMark>>;
  readonly edges: Readonly<Record<string, 'added' | 'removed'>>;
  readonly attachments: Readonly<Record<string, 'added' | 'removed'>>;
}


/** Positions from layoutFlow, without a catalogue. */
export function autoLayout(graph: FlowGraph): Positions {
  return layoutFlow(graph).positions;
}

export function toViewModel(graph: FlowGraph, layout: FlowLayout, catalogue?: Catalogue): ViewModel {
  const saved = layout ?? {};
  // A step without a saved position takes its layoutFlow one, so dragging one step of an unsaved layout keeps the rest.
  const fallback = graph.nodes.every((node) => saved[node.id]) ? {} : layoutFlow(graph, catalogue).positions;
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
      return { id: node.id, type: node.type, label: node.id, subtitle: stepTypeLabel(node.type), summary: summaryOf(node, catalogue), x: at.x, y: at.y };
    }),
    edges,
  };
}

export type KindGroup = 'entry' | 'neutral' | 'verify' | 'agent' | 'human' | 'tool' | 'guard';

const kinds: Readonly<Record<string, { readonly group: KindGroup; readonly icon: IconName }>> = {
  entry: { group: 'entry', icon: 'phone' },
  say: { group: 'entry', icon: 'speaker' },
  collect: { group: 'entry', icon: 'keypad' },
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

/**
 * The step arrow-key navigation moves to: right follows the first drawn edge out (a shared exit, a badge, only when there is no other),
 * left the first edge in, up and down the neighbours in the same layer (same x) by y.
 */
export function neighbour(model: ViewModel, id: string, direction: Direction, exits: ReadonlySet<string> = new Set()): string | undefined {
  if (direction === 'right') return (model.edges.find((e) => e.from === id && !exits.has(e.to)) ?? model.edges.find((e) => e.from === id))?.to;
  if (direction === 'left') return model.edges.find((e) => e.to === id)?.from;
  const here = model.nodes.find((n) => n.id === id);
  if (!here) return undefined;
  const layer = model.nodes.filter((n) => n.x === here.x).sort((a, b) => a.y - b.y);
  return layer[layer.findIndex((n) => n.id === id) + (direction === 'up' ? -1 : 1)]?.id;
}

/** Fit: px per side, and the zoom range a fit may pick (manual zoom goes 0.3 to 1.6). */
export const FIT = { padding: 16, minZoom: FIT_MIN, maxZoom: 1 } as const;

export interface FitView { readonly x: number; readonly y: number; readonly zoom: number; readonly floored: boolean }

/**
 * The viewport that fits the scene bounds in a width x height canvas, at most 100 percent, centred.
 * When that needs less than `floor` (FIT.minZoom unless a host lowers it) it opens at `floor` on the start step instead (floored):
 * the scene's left edge if the start card still fits, else the start card, at the left; the start card's middle
 * at the view's middle, kept inside the scene's top and bottom. `scale` (the reader's text scale) multiplies the floor and the ceiling.
 */
export function startWindow(bounds: { readonly x: number; readonly y: number; readonly w: number; readonly h: number }, start: { readonly x: number; readonly y: number } | undefined, width: number, height: number, floor: number = FIT.minZoom, scale = 1): FitView {
  const pad = FIT.padding;
  const fit = Math.min(FIT.maxZoom * scale, (width - 2 * pad) / Math.max(bounds.w, 1), (height - 2 * pad) / Math.max(bounds.h, 1));
  if (fit >= floor * scale || !start) {
    const zoom = Math.max(fit, 0);
    return { x: width / 2 - (bounds.x + bounds.w / 2) * zoom, y: height / 2 - (bounds.y + bounds.h / 2) * zoom, zoom, floored: false };
  }
  const zoom = floor * scale;
  const [viewW, viewH, edge] = [width / zoom, height / zoom, pad / zoom];
  const left = start.x + NODE_W - bounds.x <= viewW - 2 * edge ? bounds.x - edge : start.x - edge;
  const centred = start.y + NODE_H / 2 - viewH / 2;
  const top = bounds.h + 2 * edge <= viewH ? bounds.y + bounds.h / 2 - viewH / 2 : Math.min(Math.max(centred, bounds.y - edge), bounds.y + bounds.h + edge - viewH);
  return { x: -left * zoom, y: -top * zoom, zoom, floored: true };
}

/* Layout and routing model for the canvas. Pure. */

/** Card bottom to the attachment row. */
