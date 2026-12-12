/** The flow editor's document state: a pure reducer, no React and no xyflow. */
import type { FlowEdge, FlowGraph, FlowLayout, JsonValue, StepType } from '@/api';
import { COLUMN_GAP, edgeIds, layoutFlow, NODE_H, NODE_W } from '../canvas';
import { messages } from '../messages';
import { dropRoutesTo, moveEvent, withSchema } from './flowState';

export type Layout = NonNullable<FlowLayout>;
export interface Position { readonly x: number; readonly y: number }
export interface Selection {
  readonly kind: 'node' | 'edge' | null;
  readonly id: string | null;
}

interface Snapshot {
  readonly graph: FlowGraph;
  readonly layout: Layout;
}

export interface EditorState extends Snapshot {
  readonly selection: Selection;
  readonly past: readonly Snapshot[];
  readonly future: readonly Snapshot[];
  /** The graph as loaded or last saved, and its sha: `dirty` compares against it. */
  readonly baseline: FlowGraph;
  readonly baselineKey: string;
  /** Pre-drag snapshot while a node is being dragged; commitMove turns it into one undo step. */
  readonly drag: Snapshot | null;
  /** The last thing that happened or was refused, for the live region. */
  readonly notice: string | null;
}

/** The most outcomes one step may have: the server's rule (synapse/flow/model.py MAX_EVENTS). */
export const MAX_EVENTS = 12;

export interface EdgePatch { readonly event?: string; readonly to?: string; readonly line?: string | null }

export type Action =
  | { readonly type: 'reset'; readonly graph: FlowGraph; readonly layout: FlowLayout; readonly key: string }
  | { readonly type: 'select'; readonly selection: Selection }
  | { readonly type: 'addStep'; readonly stepType: StepType | undefined; readonly typeName: string; readonly position?: Position }
  | { readonly type: 'connect'; readonly from: string; readonly to: string; readonly event: string }
  | { readonly type: 'deleteSelection' }
  /** Delete one edge and select the step it left, as one undo step. */
  | { readonly type: 'deleteEdge'; readonly id: string; readonly from: string }
  | { readonly type: 'moveNode'; readonly id: string; readonly position: Position }
  | { readonly type: 'commitMove' }
  | { readonly type: 'updateNode'; readonly id: string; readonly patch: Readonly<Record<string, JsonValue>> }
  | { readonly type: 'updateEdge'; readonly id: string; readonly patch: EdgePatch }
  | { readonly type: 'setStart'; readonly id: string }
  /** A new layout for every step: one undo step, never dirty. */
  | { readonly type: 'tidy'; readonly layout: Layout }
  /** The selected step's fields under the next free id, no edges, selected. */
  | { readonly type: 'duplicateSelection' }
  /** A whole-graph edit made by a pure helper (flow state keys): one undo step, selection kept. */
  | { readonly type: 'editGraph'; readonly graph: FlowGraph; readonly notice: string | null }
  | { readonly type: 'undo' }
  | { readonly type: 'redo' };

const HISTORY_CAP = 100;
const GAP = 100;
const COLUMN = COLUMN_GAP;
const none: Selection = { kind: null, id: null };

export function initEditor(graph: FlowGraph, layout: FlowLayout, key: string): EditorState {
  return { graph, layout: layout ?? {}, selection: none, past: [], future: [], baseline: graph, baselineKey: key, drag: null, notice: null };
}

/** Deep, key-order-free equality for JSON data. A key holding undefined counts as absent, as it does on the wire. */
export function same(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  const left = Object.entries(a).filter(([, v]) => v !== undefined);
  if (left.length !== Object.values(b).filter((v) => v !== undefined).length) return false;
  const right: Readonly<Record<string, unknown>> = Object.fromEntries(Object.entries(b));
  return left.every(([key, value]) => key in right && same(value, right[key]));
}

/** Graph differs from the baseline. Layout alone never counts. */
export const isDirty = (state: EditorState) => !same(state.graph, state.baseline);

const snap = (state: EditorState): Snapshot => ({ graph: state.graph, layout: state.layout });

/** An edit: push the old document onto the undo stack, clear redo, keep the stack within the cap. */
function commit(state: EditorState, next: Partial<Snapshot> & { readonly selection?: Selection }, notice: string | null): EditorState {
  return {
    ...state,
    ...next,
    // Every content edit keeps `schema` in step with the typed fields, so a flow that drops its last one is plain again.
    ...(next.graph ? { graph: withSchema(state.graph, next.graph) } : {}),
    past: [...state.past, snap(state)].slice(-HISTORY_CAP),
    future: [],
    notice,
  };
}

const refuse = (state: EditorState, notice: string): EditorState => ({ ...state, notice });

/** `say_1`: the server takes step ids of [a-z][a-z0-9_]{0,23} only (synapse/flow/model.py STEP_ID), so no hyphen. */
function smallestId(graph: FlowGraph, type: string): string {
  const used = new Set(graph.nodes.map((node) => node.id));
  for (let n = 1; ; n += 1) {
    const tail = `_${String(n)}`;
    const id = `${type.slice(0, 24 - tail.length)}${tail}`;
    if (!used.has(id)) return id;
  }
}

/** Required fields only, empty or at their minimum. Nothing the catalogue does not list. */
function defaults(stepType: StepType): Record<string, JsonValue> {
  const fields: Record<string, JsonValue> = {};
  for (const field of stepType.fields) {
    if (!field.required) continue;
    fields[field.name] = field.kind === 'int' || field.kind === 'number' ? (field.min ?? 0) : field.kind === 'bool' ? false : '';
  }
  return fields;
}

/** Right of the selected step, else below the lowest one; then down until nothing overlaps. */
export function nextSlot(layout: Layout, selected: string | null): Position {
  const all = Object.values(layout);
  const from = selected === null ? undefined : layout[selected];
  let at: Position = from ? { x: from.x + COLUMN, y: from.y } : { x: 0, y: all.length === 0 ? 0 : Math.max(...all.map((p) => p.y)) + GAP };
  const clash = (p: Position) => all.some((o) => Math.abs(o.x - p.x) < NODE_W && Math.abs(o.y - p.y) < NODE_H);
  while (clash(at)) at = { x: at.x, y: at.y + GAP };
  return at;
}

/** The positions the canvas shows: saved ones, and layoutFlow for steps the layout misses (as toViewModel does). */
function shownLayout(graph: FlowGraph, layout: Layout): Layout {
  return graph.nodes.every((n) => layout[n.id]) ? layout : { ...layoutFlow(graph).positions, ...layout };
}

function withEdgeSelection(graph: FlowGraph, index: number): Selection {
  const id = edgeIds(graph)[index];
  return id === null || id === undefined ? none : { kind: 'edge', id };
}

function restore(state: EditorState, to: Snapshot, past: readonly Snapshot[], future: readonly Snapshot[], notice: string | null): EditorState {
  const exists = state.selection.kind === 'node' ? to.graph.nodes.some((n) => n.id === state.selection.id) : state.selection.kind === 'edge' && edgeIds(to.graph).includes(state.selection.id);
  return { ...state, ...to, past, future, drag: null, selection: exists ? state.selection : none, notice };
}

export function reduce(state: EditorState, action: Action): EditorState {
  const { graph, layout } = state;
  switch (action.type) {
    case 'reset':
      return initEditor(action.graph, action.layout, action.key);
    case 'select':
      return { ...state, selection: action.selection };
    case 'addStep': {
      if (!action.stepType) return refuse(state, messages.editor.notice.unknownType(action.typeName));
      const id = smallestId(graph, action.stepType.type);
      // Fix what the canvas shows first, so the new step neither lands on a step nor moves the others.
      const shown = shownLayout(graph, layout);
      const position = action.position ?? nextSlot(shown, state.selection.kind === 'node' ? state.selection.id : null);
      return commit(
        state,
        { graph: { ...graph, nodes: [...graph.nodes, { ...defaults(action.stepType), id, type: action.stepType.type }] }, layout: { ...shown, [id]: position }, selection: { kind: 'node', id } },
        messages.editor.notice.added(id),
      );
    }
    case 'connect': {
      const source = graph.nodes.find((n) => n.id === action.from);
      if (!source || !graph.nodes.some((n) => n.id === action.to)) return state;
      // The caller names the outcome: nothing here picks one.
      const { event } = action;
      if (graph.edges.filter((e) => e.from === action.from).length >= MAX_EVENTS) return refuse(state, messages.editor.notice.tooManyEvents(MAX_EVENTS));
      if (graph.edges.some((e) => e.from === action.from && e.event === event)) return refuse(state, messages.editor.notice.eventTaken(event));
      const next = { ...graph, edges: [...graph.edges, { from: action.from, event, to: action.to }] };
      return commit(state, { graph: next, selection: withEdgeSelection(next, next.edges.length - 1) }, messages.editor.notice.edgeAdded(action.from, action.to));
    }
    case 'deleteSelection': {
      const { kind, id } = state.selection;
      if (kind === 'node') {
        if (id === graph.start) return refuse(state, messages.editor.notice.startKept);
        const { [id ?? '']: _gone, ...rest } = layout;
        return commit(
          state,
          { graph: dropRoutesTo({ ...graph, nodes: graph.nodes.filter((n) => n.id !== id), edges: graph.edges.filter((e) => e.from !== id && e.to !== id) }, id ?? ''), layout: rest, selection: none },
          messages.editor.notice.deleted,
        );
      }
      if (kind === 'edge') {
        const index = edgeIds(graph).indexOf(id);
        const gone = graph.edges[index];
        if (!gone) return state;
        return commit(state, { graph: moveEvent({ ...graph, edges: graph.edges.filter((_, i) => i !== index) }, gone.from, gone.event, null), selection: none }, messages.editor.notice.edgeDeleted);
      }
      return state;
    }
    case 'deleteEdge': {
      const index = edgeIds(graph).indexOf(action.id);
      const gone = graph.edges[index];
      if (!gone) return state;
      return commit(state, { graph: moveEvent({ ...graph, edges: graph.edges.filter((_, i) => i !== index) }, gone.from, gone.event, null), selection: { kind: 'node', id: action.from } }, messages.editor.notice.edgeDeleted);
    }
    case 'moveNode':
      if (!graph.nodes.some((n) => n.id === action.id)) return state;
      return { ...state, layout: { ...layout, [action.id]: action.position }, drag: state.drag ?? snap(state) };
    case 'commitMove': {
      const { drag } = state;
      if (!drag) return state;
      if (same(drag.layout, layout)) return { ...state, drag: null };
      return { ...state, drag: null, past: [...state.past, drag].slice(-HISTORY_CAP), future: [] };
    }
    case 'updateNode': {
      const { id: _id, type: _type, ...patch } = action.patch;
      // A null value clears an optional field: the catalogue has no field that holds null.
      const cleared = new Set(Object.entries(patch).filter(([, v]) => v === null).map(([k]) => k));
      const apply = (n: FlowGraph['nodes'][number]) => ({ ...Object.fromEntries(Object.entries({ ...n, ...patch }).filter(([k]) => !cleared.has(k))), id: n.id, type: n.type });
      return commit(state, { graph: { ...graph, nodes: graph.nodes.map((n) => (n.id === action.id ? apply(n) : n)) } }, null);
    }
    case 'updateEdge': {
      const index = edgeIds(graph).indexOf(action.id);
      const old = graph.edges[index];
      if (!old) return state;
      const { line, ...rest } = action.patch;
      const { line: _line, ...bare } = old;
      const edge: FlowEdge = { ...bare, ...rest, ...(line === undefined ? (old.line === undefined ? {} : { line: old.line }) : line === null ? {} : { line }) };
      const moved = { ...graph, edges: graph.edges.map((e, i) => (i === index ? edge : e)) };
      // The set and routes of an event belong to its connection: a renamed event takes them along.
      const next = edge.event === old.event ? moved : moveEvent(moved, old.from, old.event, edge.event);
      return commit(state, { graph: next, selection: withEdgeSelection(next, index) }, null);
    }
    case 'setStart':
      return graph.nodes.some((n) => n.id === action.id) && action.id !== graph.start ? commit(state, { graph: { ...graph, start: action.id } }, null) : state;
    case 'tidy':
      if (same(layout, action.layout)) return state;
      return commit(state, { layout: action.layout }, null);
    case 'duplicateSelection': {
      const source = state.selection.kind === 'node' ? graph.nodes.find((n) => n.id === state.selection.id) : undefined;
      if (!source) return state;
      const id = smallestId(graph, source.type);
      // set and when name events of edges; the copy has none.
      const { set: _set, when: _when, ...rest } = source;
      const shown = shownLayout(graph, layout);
      return commit(
        state,
        { graph: { ...graph, nodes: [...graph.nodes, { ...rest, id }] }, layout: { ...shown, [id]: nextSlot(shown, source.id) }, selection: { kind: 'node', id } },
        messages.editor.notice.added(id),
      );
    }
    case 'editGraph':
      return same(action.graph, graph) ? state : commit(state, { graph: action.graph }, action.notice);
    case 'undo': {
      const previous = state.past.at(-1);
      return previous ? restore(state, previous, state.past.slice(0, -1), [snap(state), ...state.future].slice(0, HISTORY_CAP), messages.editor.notice.undone) : state;
    }
    case 'redo': {
      const [next, ...future] = state.future;
      return next ? restore(state, next, [...state.past, snap(state)].slice(-HISTORY_CAP), future, messages.editor.notice.redone) : state;
    }
  }
}
