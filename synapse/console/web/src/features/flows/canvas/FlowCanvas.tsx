import { Background, BackgroundVariant, Handle, Position, ReactFlow, useNodesInitialized, useReactFlow, useStore, type Edge, type EdgeProps, type Node, type NodeProps } from '@xyflow/react';
import { BaseEdge, EdgeLabelRenderer, getSmoothStepPath } from '@xyflow/react';
import { useEffect, useMemo, useRef, type KeyboardEvent } from 'react';
import type { Catalogue, FlowGraph, FlowLayout } from '@/api';
import { cx, Icon, IconButton, stepTypeLabel } from '@/ui';
import { messages } from '../messages';
import { FIT, kindOf, NODE_H, NODE_W, neighbour, pathMarks, startWindow, toViewModel, type Direction, type PathStep, type ViewNode } from './model';
import '@xyflow/react/dist/style.css';
import './FlowCanvas.css';

export interface CanvasSelection {
  readonly kind: 'node' | 'edge' | null;
  readonly id: string | null;
}

export interface CanvasIssue {
  readonly severity: 'error' | 'warning';
  readonly message: string;
}

export interface FlowCanvasProps {
  readonly graph: FlowGraph;
  readonly layout: FlowLayout;
  readonly catalogue?: Catalogue | undefined;
  /** False turns on dragging, connecting and the Delete key. The canvas still holds no document state. */
  readonly readOnly: boolean;
  readonly selection: CanvasSelection;
  readonly onSelect: (selection: CanvasSelection) => void;
  /** Validation issues by node id or edge id. */
  readonly issues?: Readonly<Record<string, readonly CanvasIssue[]>>;
  readonly current?: string | undefined;
  readonly path?: readonly PathStep[] | undefined;
  /** Live while a step is dragged. */
  readonly onMoveNode?: ((id: string, position: { readonly x: number; readonly y: number }) => void) | undefined;
  /** The drag ended: one undo step. */
  readonly onMoveEnd?: (() => void) | undefined;
  /** A handle-to-handle drag, source step id to target step id. */
  readonly onConnect?: ((from: string, to: string) => void) | undefined;
  /** Delete or Backspace with focus on the canvas and something selected. */
  readonly onDelete?: (() => void) | undefined;
}

interface NodeData extends Record<string, unknown> {
  label: string;
  type: string;
  subtitle: string;
  group: string;
  icon: ReturnType<typeof kindOf>['icon'];
  current: boolean;
  visited: boolean;
  issues: readonly CanvasIssue[];
  editable: boolean;
  /** The one node in the Tab order; arrow keys move between the others. */
  tabStop: boolean;
  select: () => void;
}

interface EdgeData extends Record<string, unknown> {
  event: string;
  line: string | undefined;
  taken: boolean;
  editable: boolean;
  select: () => void;
}

/** An edge label longer than this is cut with an ellipsis (CSS max-width is the same number in ch). */
const EVENT_CHARS = 16;

const worst = (issues: readonly CanvasIssue[]) => (issues.some((i) => i.severity === 'error') ? 'error' : 'warning');

function StepNode({ data, selected }: NodeProps<Node<NodeData>>) {
  const onKey = (event: KeyboardEvent) => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    data.select();
  };
  const issue = data.issues.length > 0 ? worst(data.issues) : null;
  return (
    <div
      className={cx('flows-canvas-node', `flows-canvas-kind-${data.group}`, selected && 'is-selected', data.current && 'is-current', data.visited && 'is-path', issue && `has-${issue}`)}
      tabIndex={data.tabStop ? 0 : -1}
      role="button"
      aria-label={messages.canvas.nodeLabel(data.label, stepTypeLabel(data.type))}
      aria-pressed={selected}
      aria-current={data.current ? 'step' : undefined}
      onKeyDown={onKey}
    >
      <Handle type="target" position={Position.Left} isConnectable={data.editable} />
      <Icon name={data.icon} />
      <span className="flows-canvas-title">{data.label}</span>
      {issue && (
        <span className="flows-canvas-badge">
          <Icon name={issue === 'error' ? 'x' : 'alert'} size="sm" />
          <span className="sr">{data.issues.map((i) => `${messages.canvas.issue[i.severity]}: ${i.message}`).join('. ')}</span>
        </span>
      )}
      <span className="flows-canvas-sub">{data.subtitle}</span>
      {data.current && <span className="flows-canvas-now">{messages.canvas.now}</span>}
      <Handle type="source" position={Position.Right} isConnectable={data.editable} />
    </div>
  );
}

const textEntry = (target: EventTarget) => target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));

function StepEdge({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data, selected, markerEnd }: EdgeProps<Edge<EdgeData>>) {
  const [path, labelX, labelY] = getSmoothStepPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition });
  if (!data) return null;
  return (
    <>
      <BaseEdge path={path} {...(markerEnd === undefined ? {} : { markerEnd })} className={cx('flows-canvas-edge', data.taken && 'is-path', selected && 'is-selected')} interactionWidth={16} />
      <EdgeLabelRenderer>
        <span
          className={cx('flows-canvas-edge-label nodrag nopan', data.taken && 'is-path', selected && 'is-selected')}
          style={{ transform: `translate(-50%, -50%) translate(${String(labelX)}px, ${String(labelY)}px)` }}
          onClick={data.select}
          {...(data.editable
            ? {
                role: 'button',
                // Not a Tab stop: the canvas is one stop; edges are reached from the Steps list.
                tabIndex: -1,
                'aria-label': messages.canvas.edgeLabel(data.event),
                'aria-pressed': selected,
                onKeyDown: (event: KeyboardEvent) => {
                  if (event.key !== 'Enter' && event.key !== ' ') return;
                  event.preventDefault();
                  data.select();
                },
              }
            : {})}
        >
          <span className="flows-canvas-event" title={data.event.length > EVENT_CHARS ? data.event : undefined}>{data.event}</span>
          {data.line !== undefined && <span className="flows-canvas-chip">{data.line}</span>}
        </span>
      </EdgeLabelRenderer>
    </>
  );
}

const nodeTypes = { step: StepNode };
const edgeTypes = { step: StepEdge };

const handles = [
  { type: 'target' as const, position: Position.Left, x: 0, y: NODE_H / 2, width: 1, height: 1 },
  { type: 'source' as const, position: Position.Right, x: NODE_W, y: NODE_H / 2, width: 1, height: 1 },
];

function Tools({ nodes, start }: { readonly nodes: readonly ViewNode[]; readonly start: string }) {
  const flow = useReactFlow();
  const width = useStore((state) => state.width);
  const height = useStore((state) => state.height);
  const initialized = useNodesInitialized();
  // A graph too big to read at the minimum zoom opens on its start and is panned; a small one is fitted whole.
  const fit = () => {
    const ids = startWindow(nodes, start, width, height);
    void flow.fitView({ ...FIT, duration: 0, ...(ids ? { nodes: ids.map((id) => ({ id })) } : {}) });
  };
  const latest = useRef(fit);
  useEffect(() => { latest.current = fit; });
  const sized = width > 0 && height > 0;
  useEffect(() => {
    if (initialized && sized) latest.current();
  }, [initialized, sized]);
  return (
    <div className="flows-canvas-tools" role="toolbar" aria-label="Zoom">
      <IconButton icon="plus" label={messages.canvas.zoomIn} onClick={() => void flow.zoomIn({ duration: 0 })} />
      <IconButton icon="minus" label={messages.canvas.zoomOut} onClick={() => void flow.zoomOut({ duration: 0 })} />
      <IconButton icon="fit" label={messages.canvas.fit} onClick={fit} />
    </div>
  );
}

const arrows: Readonly<Record<string, Direction>> = { ArrowRight: 'right', ArrowLeft: 'left', ArrowUp: 'up', ArrowDown: 'down' };

/** The only component that talks to xyflow. Zoom and fit never animate, so reduced motion is honoured by default. */
export function FlowCanvas({ graph, layout, catalogue, readOnly, selection, onSelect, issues = {}, current, path = [], onMoveNode, onMoveEnd, onConnect, onDelete }: FlowCanvasProps) {
  const root = useRef<HTMLDivElement>(null);
  const { model, nodes, edges } = useMemo(() => {
    const model = toViewModel(graph, layout, catalogue);
    // Exactly one node is tabbable: the selected one, else the current step, else the start.
    const known = (id: string | null | undefined) => model.nodes.some((n) => n.id === id);
    const tabStop = [selection.kind === 'node' ? selection.id : null, current, graph.start].find(known) ?? model.nodes[0]?.id;
    const marks = pathMarks(model.edges, path);
    return {
      model,
      nodes: model.nodes.map<Node<NodeData>>((n) => ({
        id: n.id,
        type: 'step',
        position: { x: n.x, y: n.y },
        width: NODE_W,
        height: NODE_H,
        handles,
        focusable: false,
        selected: selection.kind === 'node' && selection.id === n.id,
        data: {
          label: n.label, type: n.type, subtitle: n.subtitle, ...kindOf(n.type),
          current: n.id === current, visited: marks.nodes.has(n.id), issues: issues[n.id] ?? [], editable: !readOnly, tabStop: n.id === tabStop,
          select: () => { onSelect({ kind: 'node', id: n.id }); },
        },
      })),
      edges: model.edges.map<Edge<EdgeData>>((e) => ({
        id: e.id, source: e.from, target: e.to, type: 'step', focusable: false,
        selected: selection.kind === 'edge' && selection.id === e.id,
        markerEnd: { type: 'arrowclosed' as const, color: marks.edges.has(e.id) ? 'var(--accent)' : 'var(--text-3)' },
        data: { event: e.event, line: e.line, taken: marks.edges.has(e.id), editable: !readOnly, select: () => { onSelect({ kind: 'edge', id: e.id }); } },
      })),
    };
  }, [graph, layout, catalogue, readOnly, selection, onSelect, issues, current, path]);

  return (
    <div
      ref={root}
      className="flows-canvas"
      role="group"
      tabIndex={-1}
      aria-label={messages.canvas.label}
      onKeyDown={(event) => {
        if (event.target instanceof HTMLElement && event.target.classList.contains('flows-canvas-node') && !textEntry(event.target)) {
          if (event.key === 'Escape') { root.current?.focus(); return; }
          const direction = arrows[event.key];
          const from = event.target.closest('.react-flow__node')?.getAttribute('data-id');
          if (direction && from) {
            event.preventDefault();
            const to = neighbour(model, from, direction);
            if (to !== undefined) root.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(to)}"] .flows-canvas-node`)?.focus();
            return;
          }
        }
        if (readOnly || !onDelete || selection.kind === null || textEntry(event.target)) return;
        if (event.key !== 'Delete' && event.key !== 'Backspace') return;
        event.preventDefault();
        onDelete();
      }}
    >
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        nodesDraggable={!readOnly}
        nodesConnectable={!readOnly}
        onNodeDrag={(_, node) => { onMoveNode?.(node.id, node.position); }}
        onNodeDragStop={(_, node) => {
          onMoveNode?.(node.id, node.position);
          onMoveEnd?.();
        }}
        onConnect={(connection) => { onConnect?.(connection.source, connection.target); }}
        elementsSelectable={false}
        // Also what gives the node wrappers pointer events when nothing is draggable or selectable.
        onNodeClick={(_, node) => { onSelect({ kind: 'node', id: node.id }); }}
        disableKeyboardA11y
        deleteKeyCode={null}
        minZoom={0.5}
        maxZoom={1}
        elevateNodesOnSelect={false}
        // The owner chose to hide the xyflow attribution on 2026-11-13.
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={20} size={1} />
        <Tools nodes={model.nodes} start={graph.start} />
      </ReactFlow>
    </div>
  );
}
