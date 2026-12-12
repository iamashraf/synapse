/** Bundles of connections, attachments and the short texts drawn on the canvas. Pure. */
import type { Catalogue, FlowGraph, FlowNode } from '@/api';
import { formatVersion, stepTypeLabel } from '@/ui';
import { messages } from '../messages';
import { ATTACH_GAP, ATTACH_R, ATTACH_STEP, FALLBACK_EVENTS, LABEL_MAX, LABEL_W, LINE_H, MAX_TOOLS, NODE_H, NODE_W, type Positions } from './constants';

const MAX_TEXT = 28;

export function truncate(text: string): string {
  return text.length > MAX_TEXT ? `${text.slice(0, MAX_TEXT - 1)}…` : text;
}

/** Only fields the catalogue lists for the step type, and only text or string ones. */
export function textOf(node: FlowGraph['nodes'][number], catalogue: Catalogue | undefined): string | undefined {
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

export function groupBy<T>(items: readonly T[], key: (item: T) => string): Map<string, T[]> {
  const out = new Map<string, T[]>();
  for (const item of items) {
    const k = key(item);
    const list = out.get(k);
    if (list) list.push(item);
    else out.set(k, [item]);
  }
  return out;
}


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
  /** Into a shared exit (sharedExits): drawn as a badge on the source card, not as a line. */
  readonly isExit: boolean;
}

export interface Attachment {
  readonly id: string;
  readonly step: string;
  readonly kind: 'prompt' | 'tool' | 'more';
  readonly label: string;
  readonly stateChanging: boolean;
}

/** Pieces a label may break between: after a space, an underscore or a hyphen (the canvas puts a break chance after each underscore). */
export const breakable = (text: string): string[] => text.match(/[^\s_-]*[\s_-]*/g)?.filter((t) => t !== '') ?? [];

/** Advance widths of 12 px IBM Plex Sans, the larger of regular and semibold, measured in Chrome (canvas measureText). */
const GLYPHS = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_-. ,:+()'/";
const ADVANCE = [7.2,7.2,7.2,7.2,7.2,7.2,7.2,7.2,7.2,7.2,6.71,7.2,6.16,7.2,6.7,4.2,6.54,7.06,3.31,3.31,6.74,3.53,10.66,7.06,6.76,7.2,7.2,4.72,5.99,4.49,7.06,6.29,9.83,6.53,6.29,6.02,8.06,7.96,7.7,8.27,7.2,6.92,8.54,8.63,5.08,6.54,8.14,6.25,9.79,8.63,8.54,7.69,8.54,7.97,7.33,6.96,8.28,7.66,11.39,7.86,7.58,7.19,6.78,4.82,3.58,2.83,3.58,3.82,7.2,4.04,4.04,3.12,5.24];
/** Any other character: wider than every measured one. */
const WIDE = 12;
/** Width of `text` in Plex at `size` px (12: labels and summaries; 13: card titles, semibold), rounded up by 2 % for rendering. */
export const textPx = (text: string, size = 12): number => Array.from(text).reduce((sum, ch) => { const i = GLYPHS.indexOf(ch); return sum + (i < 0 ? WIDE : (ADVANCE[i] ?? WIDE)); }, 0) * (size / 12) * 1.02;

/** Lines `text` takes in `width` px, wrapped greedily at breakable pieces; a piece wider than the line breaks inside. Never fewer than the browser draws. */
export function linesOf(text: string, width: number, size = 12): number {
  let lines = 1;
  let used = 0;
  for (const piece of breakable(text)) {
    const word = textPx(piece.trimEnd(), size);
    if (used > 0 && used + word > width) { lines += 1; used = 0; }
    if (word > width) { lines += Math.ceil(word / width) - 1; used = word % width; } else used += textPx(piece, size);
  }
  return lines;
}

/** Width of a card's text: the card less its padding, icon and gap, and the column(s) its exit badges take (FlowCanvas.css has-exits-N). */
export const cardTextWidth = (exits: number): number => NODE_W - 8 - 28 - 8 - (exits === 0 ? 8 : exits <= 2 ? 34 : 62);

/**
 * The height of every card in the flow: NODE_H, plus a line for each extra line the longest step id (the title) wraps to, so every
 * title shows whole and the summary keeps its two lines. One height per flow keeps the rows even.
 */
export function cardHeight(graph: FlowGraph): number {
  const exits = sharedExits(graph);
  const lines = graph.nodes.map((n) => linesOf(n.id, cardTextWidth(new Set(graph.edges.filter((e) => e.from === n.id && exits.has(e.to)).map((e) => e.to)).size), 13));
  return NODE_H + (Math.max(1, ...lines) - 1) * LINE_H;
}

/**
 * One attachment row: circles `step` apart, labels `labelW` wide (wide enough for the longest word), `below` px from the card bottom to
 * the last label line. Labels wider than the circle spacing alternate between two levels (every second one `drop` px lower, on a dashed
 * line from its circle), so neighbours never touch and the row stays as narrow as the circles allow.
 */
export interface RowMetrics { readonly step: number; readonly labelW: number; readonly below: number; readonly drop: number }

export function rowOf(list: readonly { readonly label: string }[]): RowMetrics {
  const longest = Math.max(0, ...list.flatMap((a) => breakable(a.label).map((p) => textPx(p.trimEnd()))));
  const labelW = Math.min(LABEL_MAX, Math.max(LABEL_W, Math.ceil(longest) + 2));
  const lines = (odd: number) => Math.max(0, ...list.filter((_, i) => i % 2 === odd).map((a) => linesOf(a.label, labelW)));
  const top = ATTACH_GAP + 2 * ATTACH_R + 4;
  // Labels side by side need labelW + 4 px each; on two levels, a label's same-level neighbours are two steps away.
  if (list.length < 2 || labelW + 4 <= ATTACH_STEP) return { step: ATTACH_STEP, labelW, below: top + Math.max(lines(0), lines(1)) * LINE_H + 1, drop: 0 };
  const drop = lines(0) * LINE_H + 4;
  return { step: Math.max(ATTACH_STEP, Math.ceil((labelW + 4) / 2)), labelW, below: top + drop + lines(1) * LINE_H + 1, drop };
}

export interface FlowLayoutResult {
  readonly positions: Positions;
  readonly columns: number;
  readonly width: number;
  readonly height: number;
}

export interface Walk {
  readonly returns: ReadonlySet<number>;
  /** Steps in the order the walk first met them. */
  readonly order: readonly string[];
  /** Steps the start reaches; every step when the start is missing. */
  readonly reached: ReadonlySet<string>;
}

/**
 * The same graph with its edges in one fixed order (source step in step order, then target step id, descending), so the layout and the lines
 * do not depend on the order edges were added in. Events of one connection keep the order they were given in (the chip text reads them so).
 * Any fixed order would do; this one keeps the sample flows in the layout sweep at the 95 percent fit.
 */
export function canonical(graph: FlowGraph): FlowGraph {
  const at = new Map(graph.nodes.map((n, i) => [n.id, i]));
  const rank = (id: string) => at.get(id) ?? Number.MAX_SAFE_INTEGER;
  return { ...graph, edges: [...graph.edges].sort((a, b) => rank(a.from) - rank(b.from) || (b.to < a.to ? -1 : b.to > a.to ? 1 : 0)) };
}

/** Depth-first from the start, then from each step not yet seen, so a cycle start cannot reach is broken too. */
export function walk(graph: FlowGraph): Walk {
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

const EXIT_TYPES: ReadonlySet<string> = new Set(['escalate', 'end']);

/**
 * Escalate and end steps that two or more other steps reach and that lead nowhere: every step's way out of the call.
 * They sit in a column of their own and each source carries a badge instead of a line across the canvas.
 */
export function sharedExits(graph: FlowGraph): ReadonlySet<string> {
  const ids = new Set(graph.nodes.map((node) => node.id));
  const sources = new Map<string, Set<string>>();
  const leaves = new Set<string>();
  for (const edge of graph.edges) {
    if (!ids.has(edge.from) || !ids.has(edge.to)) continue;
    leaves.add(edge.from);
    if (edge.from !== edge.to) sources.set(edge.to, (sources.get(edge.to) ?? new Set()).add(edge.from));
  }
  return new Set(graph.nodes.filter((n) => EXIT_TYPES.has(n.type) && n.id !== graph.start && !leaves.has(n.id) && (sources.get(n.id)?.size ?? 0) >= 2).map((n) => n.id));
}

export function bundlesFrom(graph: FlowGraph, returns: ReadonlySet<number>): Bundle[] {
  const exits = sharedExits(graph);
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
    isExit: exits.has(b.to),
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
    return say.agent(label);
  }
  if (node.type === 'confirm' && action) return say.confirm(action);
  if (node.type === 'action' && action) return say.action(action);
  const queue = textValue(node['queue']);
  if (node.type === 'escalate' && queue) return say.escalate(queue);
  if (node.type === 'end') return say.end;
  return textOf(node, catalogue) ?? stepTypeLabel(node.type);
}

/** Names a step goes by on an event: its id and the agent, action, tool or queue it runs. */
const namesOf = (node: FlowNode | undefined): string[] => (node ? [node.id, ...['agent', 'action', 'tool', 'queue'].flatMap((k) => textValue(node[k]) ?? [])] : []);

/**
 * The chip's text, or '' when every event only repeats where the line goes (an event named handoff_billing into the step billing, or
 * confirm_refund into the step that confirms refund): the chip is then an icon and the names are its tooltip.
 */
export function chipLabel(bundle: Bundle, graph: FlowGraph): string {
  const names = namesOf(graph.nodes.find((n) => n.id === bundle.to));
  const implied = bundle.events.every((event) => names.some((name) => event === name || event.endsWith(`_${name}`)));
  return implied ? '' : chipText(bundle.events);
}

/** An icon chip: the icon, plus the message icon when the line says something. Its box is CHIP_H tall. */
export const ICON_CHIP = 24;
export const SAYS_W = 16;
const says = (bundle: Bundle) => bundle.lines.some((line) => line !== undefined);
/** Width of a chip's box: an icon chip, or the text estimate; the message icon adds SAYS_W either way. */
export const chipWidth = (bundle: Bundle, label: string): number => (label === '' ? ICON_CHIP : textWidth(label)) + (says(bundle) ? SAYS_W : 0);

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
