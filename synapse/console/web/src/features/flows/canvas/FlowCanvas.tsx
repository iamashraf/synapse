import { Background, BackgroundVariant, Handle, Position, ReactFlow, useReactFlow, type Edge, type EdgeProps, type Node, type NodeProps } from '@xyflow/react';
import { BaseEdge, EdgeLabelRenderer, getBezierPath } from '@xyflow/react';
import { useMemo, type KeyboardEvent } from 'react';
import type { Catalogue, FlowGraph, FlowLayout } from '@/api';
import { cx, Icon, IconButton } from '@/ui';
import { messages } from '../messages';
import { kindOf, NODE_H, NODE_W, pathMarks, toViewModel, type PathStep } from './model';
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
  /** True in this task; editing arrives with the draft editor. */
  readonly readOnly: boolean;
  readonly selection: CanvasSelection;
  readonly onSelect: (selection: CanvasSelection) => void;
  /** Validation issues by node id or edge id. */
  readonly issues?: Readonly<Record<string, readonly CanvasIssue[]>>;
  readonly current?: string | undefined;
  readonly path?: readonly PathStep[] | undefined;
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
  select: () => void;
}

interface EdgeData extends Record<string, unknown> {
  event: string;
  line: string | undefined;
  taken: boolean;
  select: () => void;
}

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
      tabIndex={0}
      role="button"
      aria-label={messages.canvas.nodeLabel(data.label, data.type)}
      aria-pressed={selected}
      aria-current={data.current ? 'step' : undefined}
      onKeyDown={onKey}
    >
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <Icon name={data.icon} />
      <span className="flows-canvas-title">{data.label}</span>
      {issue && (
        <span className="flows-canvas-badge">
          <Icon name={issue === 'error' ? 'x' : 'alert'} size="sm" />
          <span className="sr">{data.issues.map((i) => `${messages.canvas.issue[i.severity]}: ${i.message}`).join('. ')}</span>
        </span>
      )}
      <span className="flows-canvas-sub">{data.subtitle}</span>
      <Handle type="source" position={Position.Right} isConnectable={false} />
    </div>
  );
}

function StepEdge({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data, selected, markerEnd }: EdgeProps<Edge<EdgeData>>) {
  const [path, labelX, labelY] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition });
  if (!data) return null;
  return (
    <>
      <BaseEdge path={path} {...(markerEnd === undefined ? {} : { markerEnd })} className={cx('flows-canvas-edge', data.taken && 'is-path', selected && 'is-selected')} interactionWidth={16} />
      <EdgeLabelRenderer>
        <span
          className={cx('flows-canvas-edge-label nodrag nopan', data.taken && 'is-path', selected && 'is-selected')}
          style={{ transform: `translate(-50%, -50%) translate(${String(labelX)}px, ${String(labelY)}px)` }}
          onClick={data.select}
        >
          {data.event}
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

function Tools() {
  const flow = useReactFlow();
  return (
    <div className="flows-canvas-tools" role="toolbar" aria-label="Zoom">
      <IconButton icon="plus" label={messages.canvas.zoomIn} onClick={() => void flow.zoomIn({ duration: 0 })} />
      <IconButton icon="minus" label={messages.canvas.zoomOut} onClick={() => void flow.zoomOut({ duration: 0 })} />
      <IconButton icon="fit" label={messages.canvas.fit} onClick={() => void flow.fitView({ duration: 0 })} />
    </div>
  );
}

/** The only component that talks to xyflow. Zoom and fit never animate, so reduced motion is honoured by default. */
export function FlowCanvas({ graph, layout, catalogue, selection, onSelect, issues = {}, current, path = [] }: FlowCanvasProps) {
  const { nodes, edges } = useMemo(() => {
    const model = toViewModel(graph, layout, catalogue);
    const marks = pathMarks(model.edges, path);
    return {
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
          current: n.id === current, visited: marks.nodes.has(n.id), issues: issues[n.id] ?? [],
          select: () => { onSelect({ kind: 'node', id: n.id }); },
        },
      })),
      edges: model.edges.map<Edge<EdgeData>>((e) => ({
        id: e.id, source: e.from, target: e.to, type: 'step', focusable: false,
        selected: selection.kind === 'edge' && selection.id === e.id,
        markerEnd: { type: 'arrowclosed' as const, color: marks.edges.has(e.id) ? 'var(--accent)' : 'var(--text-3)' },
        data: { event: e.event, line: e.line, taken: marks.edges.has(e.id), select: () => { onSelect({ kind: 'edge', id: e.id }); } },
      })),
    };
  }, [graph, layout, catalogue, selection, onSelect, issues, current, path]);

  return (
    <div className="flows-canvas" role="group" aria-label={messages.canvas.label}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        // Also what gives the node wrappers pointer events when nothing is draggable or selectable.
        onNodeClick={(_, node) => { onSelect({ kind: 'node', id: node.id }); }}
        disableKeyboardA11y
        deleteKeyCode={null}
        minZoom={0.3}
        maxZoom={1.6}
        fitView
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={20} size={1} />
        <Tools />
      </ReactFlow>
    </div>
  );
}
