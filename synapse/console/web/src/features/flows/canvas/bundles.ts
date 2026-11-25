/** Bundles of connections, attachments and the short texts drawn on the canvas. Pure. */
import type { Catalogue, FlowGraph, FlowNode } from '@/api';
import { formatVersion, stepTypeLabel } from '@/ui';
import { messages } from '../messages';
import { FALLBACK_EVENTS, MAX_TOOLS, type Positions } from './constants';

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
 * Any fixed order would do; this one keeps lost_card_line v4 and v5 at the 95 percent fit.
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

export function bundlesFrom(graph: FlowGraph, returns: ReadonlySet<number>): Bundle[] {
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
