/** Flow graph to canvas view model. Pure: no xyflow, no React, so it is unit-tested on its own. */
import type { Catalogue, FlowGraph, FlowLayout, FlowNode } from '@/api';
import { formatVersion, stepTypeLabel, type IconName } from '@/ui';
import { messages } from '../messages';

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

/* Layout and routing model for the redesigned canvas. Pure, and not used by the canvas until it switches over. */

/** The new card height; NODE_H stays until the canvas switches over. */
export const CARD_H = 60;
/** Card bottom to the attachment row. */
export const ATTACH_GAP = 36;
/** 904 px canvas minus 16 px fit padding per side: fold the tail when the layout is wider. */
export const FOLD_WIDTH = 872;
export const FALLBACK_EVENTS = ['timeout', 'max_turns', 'error', 'failed'] as const;
export const ATTACH_R = 14;
export const ATTACH_STEP = 44;
export const CHIP_H = 18;
export const STUB_H = 18;
/** One stub plus the 6 px between it and the card or the stub before it. */
export const STUB_SLOT = 24;
/** Card bottom to the bottom of the attachment labels: an AI step is 157 px tall in all (spike). */
export const ATTACH_BELOW = 97;
/** An attachment label is this wide, centred under its circle. */
export const LABEL_W = 44;
/** Past this many tools the row shows 5 and a "+N" attachment. */
const MAX_TOOLS = 6;
const ROW_SPACE = 24;
const MIN_GAP = 48;
const LANE = 24;
/** Column spacing for the first routing pass, before the real gaps are known. */
const PROVISIONAL = 100_000;

export interface Bundle {
  /** `${from}>${to}` */
  readonly id: string;
  readonly from: string;
  readonly to: string;
  /** Ids from edgeIds(graph), in graph order. */
  readonly edgeIds: readonly string[];
  readonly events: readonly string[];
  readonly lines: readonly (string | undefined)[];
  readonly isReturn: boolean;
  /** Every event is in FALLBACK_EVENTS. */
  readonly fallback: boolean;
}

export interface Attachment {
  readonly id: string;
  readonly step: string;
  readonly kind: 'prompt' | 'tool' | 'more';
  readonly label: string;
  readonly stateChanging: boolean;
}

export interface FlowLayoutResult {
  readonly positions: Positions;
  readonly columns: number;
  readonly width: number;
  readonly height: number;
}

interface Walk {
  readonly returns: ReadonlySet<number>;
  /** Steps in the order the walk first met them. */
  readonly order: readonly string[];
  /** Steps the start reaches; every step when the start is missing. */
  readonly reached: ReadonlySet<string>;
}

/** Depth-first from the start, then from each step not yet seen, so a cycle start cannot reach is broken too. */
function walk(graph: FlowGraph): Walk {
  const keys = edgeIds(graph);
  const out = new Map<string, number[]>();
  graph.edges.forEach((edge, index) => {
    if (keys[index] === null) return;
    const list = out.get(edge.from);
    if (list) list.push(index);
    else out.set(edge.from, [index]);
  });
  const state = new Map<string, 'open' | 'done'>();
  const returns = new Set<number>();
  const order: string[] = [];
  const visit = (root: string) => {
    if (state.has(root)) return;
    state.set(root, 'open');
    order.push(root);
    const stack = [{ id: root, next: 0 }];
    for (let top = stack.at(-1); top; top = stack.at(-1)) {
      const index = out.get(top.id)?.[top.next];
      if (index === undefined) {
        state.set(top.id, 'done');
        stack.pop();
        continue;
      }
      top.next += 1;
      const to = graph.edges[index]?.to ?? '';
      const seen = state.get(to);
      if (seen === 'open') returns.add(index);
      else if (seen === undefined) {
        state.set(to, 'open');
        order.push(to);
        stack.push({ id: to, next: 0 });
      }
    }
  };
  const ids = graph.nodes.map((node) => node.id);
  const hasStart = ids.includes(graph.start);
  if (hasStart) visit(graph.start);
  const reached = new Set(hasStart ? order : ids);
  for (const id of ids) visit(id);
  return { returns, order, reached };
}

/** Indexes into graph.edges of the edges that go back to a step on the walk's stack; a self-edge is one. */
export function returnEdges(graph: FlowGraph): ReadonlySet<number> {
  return walk(graph).returns;
}

const fallbacks: ReadonlySet<string> = new Set(FALLBACK_EVENTS);

function bundlesFrom(graph: FlowGraph, returns: ReadonlySet<number>): Bundle[] {
  const keys = edgeIds(graph);
  const found = new Map<string, { from: string; to: string; edgeIds: string[]; events: string[]; lines: (string | undefined)[]; returns: number }>();
  graph.edges.forEach((edge, index) => {
    const key = keys[index];
    if (key === null || key === undefined) return;
    const id = `${edge.from}>${edge.to}`;
    const bundle = found.get(id) ?? { from: edge.from, to: edge.to, edgeIds: [], events: [], lines: [], returns: 0 };
    found.set(id, bundle);
    bundle.edgeIds.push(key);
    bundle.events.push(edge.event);
    bundle.lines.push(edge.line);
    if (returns.has(index)) bundle.returns += 1;
  });
  return [...found].map(([id, b]) => ({
    id, from: b.from, to: b.to, edgeIds: b.edgeIds, events: b.events, lines: b.lines,
    isReturn: b.returns === b.edgeIds.length,
    fallback: b.events.every((event) => fallbacks.has(event)),
  }));
}

/** One bundle per source and target pair, in the order of each pair's first edge. A bundle is a return when all its edges are. */
export function bundlesOf(graph: FlowGraph): Bundle[] {
  return bundlesFrom(graph, walk(graph).returns);
}

const textValue = (value: unknown): string | undefined => (typeof value === 'string' && value.trim() !== '' ? value.trim() : undefined);
const toolsOf = (node: FlowNode): string[] => (Array.isArray(node['tools']) ? [...new Set(node['tools'].filter((t): t is string => typeof t === 'string'))] : []);

/** What each AI step may use: its prompt, then each tool; past 6 tools, 5 and a "+N". */
export function attachmentsOf(graph: FlowGraph, catalogue: Catalogue | undefined): Readonly<Record<string, readonly Attachment[]>> {
  const out: Record<string, Attachment[]> = {};
  for (const node of graph.nodes) {
    if (node.type !== 'agent') continue;
    const agent = catalogue?.agents.find((a) => a.id === node['agent']);
    const version = agent?.promptVersion;
    const tools = toolsOf(node).map((name) => {
      const info = catalogue?.tools.find((t) => t.name === name);
      return { id: `${node.id}:tool:${name}`, step: node.id, kind: 'tool' as const, label: info?.label ?? name, stateChanging: info?.stateChanging ?? false };
    });
    const shown = tools.length > MAX_TOOLS ? tools.slice(0, MAX_TOOLS - 1) : tools;
    const hidden = tools.slice(shown.length);
    out[node.id] = [
      { id: `${node.id}:prompt`, step: node.id, kind: 'prompt', label: messages.canvas.attachment.prompt(version ? formatVersion(version) : undefined), stateChanging: false },
      ...shown,
      ...(hidden.length > 0 ? [{ id: `${node.id}:more`, step: node.id, kind: 'more' as const, label: messages.canvas.attachment.more(hidden.length), stateChanging: hidden.some((t) => t.stateChanging) }] : []),
    ];
  }
  return out;
}

/** The one summary line of a card. */
export function summaryOf(node: FlowNode, catalogue: Catalogue | undefined): string {
  const say = messages.canvas.summary;
  const action = textValue(node['action']) ?? textValue(node['tool']);
  if (node.type === 'agent') {
    const id = textValue(node['agent']);
    const label = catalogue?.agents.find((a) => a.id === id)?.label ?? id ?? stepTypeLabel(node.type);
    return say.agent(label, toolsOf(node).length);
  }
  if (node.type === 'confirm' && action) return say.confirm(action);
  if (node.type === 'action' && action) return say.action(action);
  const queue = textValue(node['queue']);
  if (node.type === 'escalate' && queue) return say.escalate(queue);
  if (node.type === 'end') return say.end;
  return textOf(node, catalogue) ?? stepTypeLabel(node.type);
}

const cut = (text: string) => (text.length > 18 ? `${text.slice(0, 18)}…` : text);

/** Chip text: one event, two joined, or the first and "+N"; each name cut at 18 characters. */
export function chipText(events: readonly string[]): string {
  const [first = '', second] = events;
  if (second === undefined) return cut(first);
  return events.length === 2 ? `${cut(first)} · ${cut(second)}` : `${cut(first)} +${String(events.length - 1)}`;
}

/** Estimated width of a chip or stub: 7 px per character plus 2 x 7 padding and the border. An upper bound for the 10.5 px chip font. */
export const textWidth = (text: string): number => 7 * text.length + 16;

export const stubText = (bundle: Bundle): string => `${bundle.to} ${chipText(bundle.events)}`;

export type LegKind = 'right' | 'top' | 'bottom' | 'fold' | 'back';
export type Point = readonly [number, number];

export interface Leg {
  readonly bundle: Bundle;
  readonly kind: LegKind;
  /** Corners of the orthogonal path, first at the source, last on the target. */
  readonly points: readonly Point[];
}

export interface Plan {
  readonly legs: readonly Leg[];
  /** Left edge of each AI step's attachment row (circle boxes). */
  readonly rows: Readonly<Record<string, number>>;
  /** x of each vertical line leaving a card's top or bottom, by step. */
  readonly verticals: Readonly<Record<string, { readonly top: readonly number[]; readonly bottom: readonly number[] }>>;
  /** Vertical lanes used right of each column, keyed by the column's right edge. */
  readonly lanes: ReadonlyMap<number, number>;
}

/** Offsets for n ports spread around 0, at most `step` apart and inside the card's height less 6 px each end. */
function spread(n: number, step: number): number[] {
  const gap = n > 1 ? Math.min(step, (CARD_H - 12) / (n - 1)) : 0;
  return Array.from({ length: n }, (_, i) => (i - (n - 1) / 2) * gap);
}

function groupBy<T>(items: readonly T[], key: (item: T) => string): Map<string, T[]> {
  const out = new Map<string, T[]>();
  for (const item of items) {
    const k = key(item);
    const list = out.get(k);
    if (list) list.push(item);
    else out.set(k, [item]);
  }
  return out;
}

interface Rect { readonly x: number; readonly y: number; readonly w: number; readonly h: number }
interface Choice { readonly kind: LegKind; readonly y?: number }

/** A segment (zero width or height) or box comes within `pad` of another box. */
const near = (a: Rect, b: Rect, pad: number) => a.x < b.x + b.w + pad && b.x - pad < a.x + a.w && a.y < b.y + b.h + pad && b.y - pad < a.y + a.h;
const hSeg = (x1: number, x2: number, y: number): Rect => ({ x: Math.min(x1, x2), y, w: Math.abs(x2 - x1), h: 0 });
const vSeg = (x: number, y1: number, y2: number): Rect => ({ x, y: Math.min(y1, y2), w: 0, h: Math.abs(y2 - y1) });
/** Width of an attachment row's labels, which are wider than its circles. */
export const rowWidth = (count: number): number => (count - 1) * ATTACH_STEP + LABEL_W;
/** The leftmost an attachment row (labels included) can reach under a card at x, whichever lines leave the card's bottom. */
const rowReach = (x: number, count: number) => Math.min(x + NODE_W / 2 - rowWidth(count) / 2, x + NODE_W - 64 - rowWidth(count));

/**
 * Where each drawn bundle leaves and enters, and the corners of its path, from the positions alone.
 * Shared by layoutFlow (to size the gaps) and sceneOf (to draw), so both agree.
 * A line that passes other columns (or leaves an AI step's corner) runs in its target's row when that row is clear
 * of cards, stubs and attachment rows; else in the nearest clear row, turning in a lane of the gap before its target.
 */
export function planOf(graph: FlowGraph, positions: Positions, bundles: readonly Bundle[], attachments: Readonly<Record<string, readonly Attachment[]>>): Plan {
  const ai = new Set(graph.nodes.filter((node) => node.type === 'agent').map((node) => node.id));
  const at = (id: string) => positions[id] ?? { x: 0, y: 0 };
  const drawn = bundles.filter((b) => !b.isReturn && positions[b.from] && positions[b.to]);
  const xs = [...new Set(Object.values(positions).map((p) => p.x))];
  const skips = (from: number, to: number) => xs.some((x) => x >= from + NODE_W && x + NODE_W <= to);
  const isFold = (b: Bundle) => at(b.to).x === at(b.from).x && at(b.to).y > at(b.from).y;
  /** Left edge of the gap before x: the right edge of the nearest column left of it. */
  const gapLeft = (x: number) => {
    const lefts = xs.map((v) => v + NODE_W).filter((r) => r <= x);
    return lefts.length > 0 ? Math.max(...lefts) : x - MIN_GAP;
  };

  // What a line must keep clear of: cards, stubs (full text width) and attachment rows with their labels (wherever the row may slide).
  const obstacles: { readonly owner: string; readonly card: boolean; readonly box: Rect; readonly line?: boolean }[] = [];
  for (const [id, p] of Object.entries(positions)) obstacles.push({ owner: id, card: true, box: { x: p.x, y: p.y, w: NODE_W, h: CARD_H } });
  const stubCount = new Map<string, number>();
  for (const b of bundles) {
    const p = positions[b.from];
    if (!b.isReturn || !p) continue;
    const k = stubCount.get(b.from) ?? 0;
    stubCount.set(b.from, k + 1);
    const above = (attachments[b.from]?.length ?? 0) > 0;
    obstacles.push({ owner: b.from, card: false, box: { x: p.x, y: above ? p.y - 6 - STUB_H - STUB_SLOT * k : p.y + CARD_H + 6 + STUB_SLOT * k, w: textWidth(stubText(b)), h: STUB_H } });
  }
  for (const [step, list] of Object.entries(attachments)) {
    const p = positions[step];
    if (!p || list.length === 0) continue;
    const left = rowReach(p.x, list.length);
    // From the card bottom: the band down to the circles carries the dashed attachment lines.
    obstacles.push({ owner: step, card: false, box: { x: left, y: p.y + CARD_H, w: p.x + NODE_W - left, h: ATTACH_BELOW } });
  }
  const outer = Math.min(0, ...obstacles.map((o) => o.box.y)) - 12;
  /** Clear of everything but the source's own boxes and the target's card. Crossing another line is fine; running along it is not. */
  const clear = (segs: readonly Rect[], from: string, to: string) =>
    segs.every((seg) => obstacles.every((o) => o.owner === from || (o.owner === to && o.card) || (o.line === true && seg.h > 0) || !near(seg, o.box, 10)));
  /** Candidate rows for a run from x1 to x2: the target's entry first, then just above or below each box in the way, nearest first. */
  const rowsNear = (x1: number, x2: number, e: number) => {
    const ys = [e];
    for (const o of obstacles) if (o.box.x < x2 && x1 < o.box.x + o.box.w) ys.push(o.box.y - 12, o.box.y + o.box.h + 12);
    return [...new Set(ys)].sort((a, b) => Math.abs(a - e) - Math.abs(b - e) || a - b);
  };

  // Entry heights on each target's left side. Lines from above enter higher the closer their source, lines from below lower, so none cross.
  const entry = new Map<string, number>();
  for (const [to, list] of groupBy(drawn.filter((b) => !isFold(b)), (b) => b.to)) {
    const centre = at(to).y + CARD_H / 2;
    const side = (b: Bundle) => Math.sign(at(b.from).y + CARD_H / 2 - centre);
    const sorted = [...list].sort((a, b) => side(a) - side(b) || (side(a) < 0 ? at(b.from).x - at(a.from).x : at(a.from).x - at(b.from).x) || at(a.from).y - at(b.from).y);
    spread(sorted.length, 20).forEach((offset, i) => { const b = sorted[i]; if (b) entry.set(b.id, centre + offset); });
  }

  const legs = new Map<string, Leg>();
  const verticals: Record<string, { top: number[]; bottom: number[] }> = {};
  const lanes = new Map<number, number>();
  /** The next free lane of the gap whose left edge is `key`. */
  const take = (key: number) => {
    const k = lanes.get(key) ?? 0;
    lanes.set(key, k + 1);
    return key + 16 + LANE * k;
  };
  const bySource = groupBy(drawn, (b) => b.from);
  for (const from of [...bySource.keys()].sort((a, b) => at(a).y - at(b).y || at(a).x - at(b).x)) {
    const list = bySource.get(from) ?? [];
    const s = at(from);
    const right = s.x + NODE_W;
    const bottom = s.y + CARD_H;
    const mid = s.y + CARD_H / 2;
    const into = (b: Bundle) => entry.get(b.id) ?? at(b.to).y;
    // The right side faces a target that is level with the card and not past another column.
    const faces = list.some((b) => !isFold(b) && at(b.to).x >= right && !skips(s.x, at(b.to).x) && Math.abs(at(b.to).y - s.y) < CARD_H);
    const sideOf = (y: number) => (y < s.y - 6 ? 'top' : y > bottom + 6 ? 'bottom' : undefined);
    const edge = (side: 'top' | 'bottom') => (side === 'top' ? s.y : bottom);
    const choose = (b: Bundle): Choice => {
      const t = at(b.to);
      if (isFold(b)) return { kind: 'fold' };
      if (t.x < right) return { kind: 'back' };
      const skip = skips(s.x, t.x);
      if (!skip && !(ai.has(from) && faces && Math.abs(t.y - s.y) >= CARD_H)) return { kind: 'right' };
      const e = into(b);
      const cx = right - 12;
      const direct = sideOf(e);
      // A row taken by one line is kept clear for the next, so two lines never run on top of each other.
      const keep = (choice: Choice, x1: number, x2: number, y: number): Choice => { obstacles.push({ owner: '', card: false, box: hSeg(x1, x2, y), line: true }); return choice; };
      if (direct && clear([vSeg(cx, edge(direct), e), hSeg(cx, t.x, e)], from, b.to)) return keep({ kind: direct }, cx, t.x, e);
      if (!skip) return { kind: 'right' };
      // The lane `tail` will take next in that gap.
      const gx = gapLeft(t.x) + 16 + LANE * (lanes.get(gapLeft(t.x)) ?? 0);
      for (const y of rowsNear(s.x, t.x, e)) {
        const side = sideOf(y);
        if (side && clear([vSeg(cx, edge(side), y), hSeg(cx, gx, y), vSeg(gx, y, e)], from, b.to)) return keep({ kind: side, y }, cx, gx, y);
      }
      const lx = right + 16;
      const y = rowsNear(right, t.x, e).find((v) => clear([vSeg(lx, mid, v), hSeg(lx, gx, v), vSeg(gx, v, e)], from, b.to)) ?? outer;
      return keep({ kind: 'right', y }, lx, gx, y);
    };
    const choices = new Map(list.map((b) => [b.id, choose(b)]));
    const of = (kind: LegKind) => list.filter((b) => choices.get(b.id)?.kind === kind);
    const run = (b: Bundle) => (isFold(b) ? at(b.to).y : (choices.get(b.id)?.y ?? into(b)));
    /** Into the target: from a lane in the gap before it when the line ran in another row. */
    const tail = (b: Bundle, y: number): Point[] => {
      const t = at(b.to);
      if (y === into(b)) return [[t.x, into(b)]];
      const gx = take(gapLeft(t.x));
      return [[gx, y], [gx, into(b)], [t.x, into(b)]];
    };

    // Top and bottom exits: the nearest row leaves closest to the corner, so a farther line never crosses a nearer one.
    const top = of('top').sort((a, b) => run(b) - run(a));
    const below = [...of('bottom'), ...of('fold')].sort((a, b) => run(a) - run(b));
    // A folded step's line keeps its chip inside the card's width when it can.
    const cornerX = (i: number) => right - 12 - 12 * i;
    const belowX = below.map((b, i) => (isFold(b) ? Math.min(cornerX(i), right - textWidth(chipText(b.events)) / 2 - 2) : cornerX(i)));
    verticals[from] = { top: top.map((_, i) => cornerX(i)), bottom: belowX };
    top.forEach((b, i) => legs.set(b.id, { bundle: b, kind: 'top', points: [[cornerX(i), s.y], [cornerX(i), run(b)], ...tail(b, run(b))] }));
    below.forEach((b, i) => {
      const x = belowX[i] ?? cornerX(i);
      legs.set(b.id, isFold(b)
        ? { bundle: b, kind: 'fold', points: [[x, bottom], [x, at(b.to).y]] }
        : { bundle: b, kind: 'bottom', points: [[x, bottom], [x, run(b)], ...tail(b, run(b))] });
    });

    // Right-side exits, 12 px apart in row order. A line that turns takes a lane: the innermost goes to the farthest row.
    const side = [...of('right'), ...of('back')].sort((a, b) => run(a) - run(b));
    const exits = new Map(spread(side.length, 12).map((offset, i) => [side[i]?.id ?? '', mid + offset]));
    const turning = side.filter((b) => choices.get(b.id)?.kind === 'back' || exits.get(b.id) !== run(b));
    const up = turning.filter((b) => run(b) < (exits.get(b.id) ?? mid));
    const down = turning.filter((b) => !up.includes(b)).reverse();
    const laneX = new Map([...up, ...down].map((b) => [b.id, take(right)]));
    for (const b of side) {
      const y = exits.get(b.id) ?? mid;
      const t = at(b.to);
      const x = laneX.get(b.id);
      if (x === undefined) legs.set(b.id, { bundle: b, kind: 'right', points: [[right, y], [t.x, y]] });
      else if (choices.get(b.id)?.kind === 'back') legs.set(b.id, { bundle: b, kind: 'back', points: [[right, y], [x, y], [x, t.y - 16], [t.x - 16, t.y - 16], [t.x - 16, into(b)], [t.x, into(b)]] });
      else legs.set(b.id, { bundle: b, kind: 'right', points: [[right, y], [x, y], [x, run(b)], ...tail(b, run(b))] });
    }
  }

  // Attachment rows sit under the card, never past its right edge and left of every line that leaves its bottom.
  const rows: Record<string, number> = {};
  for (const [step, list] of Object.entries(attachments)) {
    const s = positions[step];
    if (!s || list.length === 0) continue;
    const width = (list.length - 1) * ATTACH_STEP + 2 * ATTACH_R;
    // 16 px: the 44 px label under a circle stays 8 px clear of the line.
    const limit = Math.min(s.x + NODE_W, ...(verticals[step]?.bottom ?? []).map((x) => x - 16));
    rows[step] = Math.min(s.x + NODE_W / 2 - width / 2, limit - width);
  }
  return { legs: drawn.flatMap((b) => legs.get(b.id) ?? []), rows, verticals, lanes };
}

/** Layers by longest path (returns dropped), unreachable steps last, each layer ordered by its neighbours' mean row. */
function rank(graph: FlowGraph, walked: Walk, bundles: readonly Bundle[]): string[][] {
  const drawn = bundles.filter((b) => !b.isReturn && walked.reached.has(b.from) && walked.reached.has(b.to));
  const preds = groupBy(drawn, (b) => b.to);
  const succs = groupBy(drawn, (b) => b.from);
  const waiting = new Map<string, number>([...preds].map(([id, list]) => [id, list.length]));
  const layer = new Map<string, number>();
  const queue = graph.nodes.map((node) => node.id).filter((id) => walked.reached.has(id) && !waiting.has(id));
  for (const id of queue) {
    const here = layer.get(id) ?? 0;
    layer.set(id, here);
    for (const b of succs.get(id) ?? []) {
      layer.set(b.to, Math.max(layer.get(b.to) ?? 0, here + 1));
      const left = (waiting.get(b.to) ?? 1) - 1;
      waiting.set(b.to, left);
      if (left === 0) queue.push(b.to);
    }
  }
  const last = Math.max(-1, ...layer.values()) + 1;
  const layers: string[][] = [];
  for (const id of walked.order) {
    const l = walked.reached.has(id) ? (layer.get(id) ?? 0) : last;
    layer.set(id, l);
    (layers[l] ??= []).push(id);
  }
  const row = new Map<string, number>();
  const reindex = (list: readonly string[]) => { list.forEach((id, i) => row.set(id, i)); };
  layers.forEach(reindex);
  const sortBy = (l: number, near: Map<string, Bundle[]>, other: (b: Bundle) => string) => {
    const list = layers[l] ?? [];
    const key = new Map(list.map((id) => {
      const rows = (near.get(id) ?? []).map(other).filter((n) => layer.get(n) !== l).map((n) => row.get(n) ?? 0);
      return [id, rows.length > 0 ? rows.reduce((a, b) => a + b, 0) / rows.length : (row.get(id) ?? 0)];
    }));
    list.sort((a, b) => (key.get(a) ?? 0) - (key.get(b) ?? 0));
    reindex(list);
  };
  for (let l = 1; l < layers.length; l += 1) sortBy(l, preds, (b) => b.from);
  for (let l = layers.length - 2; l >= 0; l -= 1) sortBy(l, succs, (b) => b.to);
  return layers.filter((list) => list.length > 0);
}

/** Last-column steps with one incoming line and none out move under their source, one per source. */
function tailFolds(layers: readonly (readonly string[])[], bundles: readonly Bundle[]): Map<string, string> {
  const drawn = bundles.filter((b) => !b.isReturn);
  const lastLayer = layers.at(-1) ?? [];
  const folds = new Map<string, string>();
  const used = new Set<string>();
  for (const id of lastLayer) {
    const into = drawn.filter((b) => b.to === id);
    const source = into[0]?.from;
    if (into.length !== 1 || source === undefined || used.has(source) || lastLayer.includes(source) || drawn.some((b) => b.from === id)) continue;
    folds.set(id, source);
    used.add(source);
  }
  return folds;
}

function place(graph: FlowGraph, layers: readonly (readonly string[])[], folds: ReadonlyMap<string, string>, bundles: readonly Bundle[], attachments: Readonly<Record<string, readonly Attachment[]>>): FlowLayoutResult {
  const child = new Map([...folds].map(([c, parent]) => [parent, c]));
  const cols = layers
    .map((list) => list.filter((id) => !folds.has(id)).flatMap((id) => { const c = child.get(id); return c === undefined ? [id] : [id, c]; }))
    .filter((list) => list.length > 0);
  const stubs = new Map<string, number>();
  for (const b of bundles) if (b.isReturn) stubs.set(b.from, (stubs.get(b.from) ?? 0) + 1);
  const hasRow = (id: string) => (attachments[id]?.length ?? 0) > 0;
  const above = (id: string) => (hasRow(id) ? (stubs.get(id) ?? 0) * STUB_SLOT : 0);
  const below = (id: string) => (hasRow(id) ? ATTACH_BELOW : (stubs.get(id) ?? 0) * STUB_SLOT);

  // Stack each column; a step with a step folded under it leaves room for that line's chip.
  const y = new Map<string, number>();
  const colOf = new Map<string, number>();
  cols.forEach((list, c) => {
    let cursor = 0;
    for (const id of list) {
      colOf.set(id, c);
      cursor += above(id);
      y.set(id, cursor);
      cursor += CARD_H + below(id) + ROW_SPACE + (child.has(id) ? CHIP_H + 6 : 0);
    }
  });
  const yOf = (id: string) => y.get(id) ?? 0;

  // Line each column up with the column before: the middle target (in row order) sits level with its source.
  const drawn = bundles.filter((b) => !b.isReturn && colOf.has(b.from) && colOf.has(b.to));
  for (let c = 1; c < cols.length; c += 1) {
    const first = c - (c % LAYERS_PER_BAND);
    if (c === first) continue;
    const into = drawn.filter((b) => colOf.get(b.to) === c && (colOf.get(b.from) ?? c) < c && (colOf.get(b.from) ?? -1) >= first);
    const near = into.filter((b) => colOf.get(b.from) === c - 1);
    const pick = (near.length > 0 ? near : into).sort((a, b) => yOf(a.to) - yOf(b.to));
    const anchor = pick[Math.floor((pick.length - 1) / 2)];
    if (!anchor) continue;
    const shift = yOf(anchor.from) - yOf(anchor.to);
    for (const id of cols[c] ?? []) y.set(id, yOf(id) + shift);
  }

  // Bands of 8 layers, each under the one before.
  let bandTop = 0;
  for (let first = 0; first < cols.length; first += LAYERS_PER_BAND) {
    const ids = cols.slice(first, first + LAYERS_PER_BAND).flat();
    const top = Math.min(...ids.map((id) => yOf(id) - above(id)));
    const bottom = Math.max(...ids.map((id) => yOf(id) + CARD_H + below(id)));
    for (const id of ids) y.set(id, yOf(id) - top + bandTop);
    bandTop += bottom - top + BAND_GAP;
  }

  // Route once with columns far apart to learn the lanes, chips and attachment overhang of each gap, then set the gaps.
  const xAt = (xs: readonly number[]) => Object.fromEntries([...colOf].map(([id, c]) => [id, { x: xs[c % LAYERS_PER_BAND] ?? 0, y: yOf(id) }]));
  const count = Math.min(cols.length, LAYERS_PER_BAND);
  const trial = planOf(graph, xAt(Array.from({ length: count }, (_, k) => k * PROVISIONAL)), bundles, attachments);
  const column = (x: number) => Math.round(x / PROVISIONAL);
  const chips = new Array<number>(count).fill(0);
  // Past 3 lines into one step the entries are under 20 px apart, so their chips stagger back along the run: leave room for that.
  const fanIn = new Map<string, number>();
  for (const leg of trial.legs) if (leg.kind !== 'fold') fanIn.set(leg.bundle.to, (fanIn.get(leg.bundle.to) ?? 0) + 1);
  for (const leg of trial.legs) {
    const target = column(leg.points.at(-1)?.[0] ?? 0);
    const n = fanIn.get(leg.bundle.to) ?? 1;
    const staggers = n > 3 ? Math.ceil((CHIP_H + 2) * (n - 1) / (CARD_H - 12)) : 1;
    const w = textWidth(chipText(leg.bundle.events));
    if (leg.kind !== 'fold') chips[target] = Math.max(chips[target] ?? 0, staggers * (w + 14) - 14);
  }
  const overhang = new Array<number>(count).fill(0);
  // The furthest a row may reach, as the routing assumes it does, so the gaps keep it clear of the column before.
  for (const [step, list] of Object.entries(attachments)) {
    const k = colOf.get(step) ?? 0;
    if (list.length > 0) overhang[k % LAYERS_PER_BAND] = Math.max(overhang[k % LAYERS_PER_BAND] ?? 0, -rowReach(0, list.length));
  }
  const colX = [overhang[0] ?? 0];
  for (let k = 0; k + 1 < count; k += 1) {
    const turns = LANE * (trial.lanes.get(k * PROVISIONAL + NODE_W) ?? 0);
    const gap = Math.max(MIN_GAP + turns + (chips[k + 1] ?? 0), turns + 24 + (overhang[k + 1] ?? 0));
    colX.push((colX[k] ?? 0) + NODE_W + gap);
  }
  const positions = xAt(colX);

  // Bounds: cards, stubs, attachment rows with their labels, and line paths (the same as sceneOf's bounds, chips aside: they sit on the lines).
  const final = planOf(graph, positions, bundles, attachments);
  const boxes: [number, number, number, number][] = [];
  for (const [id, p] of Object.entries(positions)) {
    const rowLeft = final.rows[id];
    const count = attachments[id]?.length ?? 0;
    const pad = LABEL_W / 2 - ATTACH_R;
    const left = rowLeft === undefined ? p.x : Math.min(p.x, rowLeft - pad);
    const right = rowLeft === undefined ? p.x + NODE_W : Math.max(p.x + NODE_W, rowLeft + (count - 1) * ATTACH_STEP + 2 * ATTACH_R + pad);
    boxes.push([left, p.y - above(id), right, p.y + CARD_H + below(id)]);
  }
  for (const b of bundles) {
    const p = positions[b.from];
    if (b.isReturn && p) boxes.push([p.x, p.y, p.x + textWidth(stubText(b)), p.y]);
  }
  for (const leg of final.legs) for (const [x, py] of leg.points) boxes.push([x, py, x, py]);
  const minX = Math.min(...boxes.map((b) => b[0]));
  const minY = Math.min(...boxes.map((b) => b[1]));
  const shifted: Record<string, { x: number; y: number }> = {};
  for (const [id, p] of Object.entries(positions)) shifted[id] = { x: p.x - minX, y: p.y - minY };
  return {
    positions: shifted,
    columns: count,
    width: boxes.length > 0 ? Math.max(...boxes.map((b) => b[2])) - minX : 0,
    height: boxes.length > 0 ? Math.max(...boxes.map((b) => b[3])) - minY : 0,
  };
}

/** Three-ish columns for the redesigned canvas: bundles, returns dropped, tail folded when wider than FOLD_WIDTH, wrapped in bands of 8 layers. */
export function layoutFlow(graph: FlowGraph, catalogue?: Catalogue): FlowLayoutResult {
  const walked = walk(graph);
  const bundles = bundlesFrom(graph, walked.returns);
  const attachments = attachmentsOf(graph, catalogue);
  const layers = rank(graph, walked, bundles);
  const once = place(graph, layers, new Map(), bundles, attachments);
  if (layers.length > LAYERS_PER_BAND || once.width <= FOLD_WIDTH) return once;
  const folds = tailFolds(layers, bundles);
  return folds.size === 0 ? once : place(graph, layers, folds, bundles, attachments);
}
