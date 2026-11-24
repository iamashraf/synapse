import { useEffect, useRef, type KeyboardEvent } from 'react';
import type { FlowGraph } from '@/api';
import { Icon, stepTypeLabel } from '@/ui';
import { edgeIds, kindOf, type CanvasIssue } from '../canvas';
import { messages } from '../messages';
import type { Selection } from './state';
import './StepList.css';

const m = messages.editor.list;

interface Props {
  readonly graph: FlowGraph;
  readonly selection: Selection;
  readonly onSelect: (selection: Selection) => void;
  /** Absent when read only: no Delete key. */
  readonly onDelete?: (() => void) | undefined;
  readonly issues?: Readonly<Record<string, readonly CanvasIssue[]>> | undefined;
}

export interface Row { readonly selection: Selection & { readonly id: string }; readonly depth: number }

/** Steps in graph order (start first, then breadth first, unreachable last), each followed by its outgoing edges. */
export function rowsOf(graph: FlowGraph): Row[] {
  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  const order: string[] = byId.has(graph.start) ? [graph.start] : [];
  for (const id of order) for (const e of graph.edges) if (e.from === id && byId.has(e.to) && !order.includes(e.to)) order.push(e.to);
  for (const n of graph.nodes) if (!order.includes(n.id)) order.push(n.id);
  const keys = edgeIds(graph);
  const rows: Row[] = [];
  for (const id of order) {
    rows.push({ selection: { kind: 'node', id }, depth: 0 });
    graph.edges.forEach((e, i) => { const key = keys[i]; if (e.from === id && key !== null && key !== undefined) rows.push({ selection: { kind: 'edge', id: key }, depth: 1 }); });
  }
  return rows;
}

/** The keyboard and screen-reader twin of the canvas. Selection is the editor's, shared with the canvas. */
export function StepList({ graph, selection, onSelect, onDelete, issues }: Props) {
  const rows = rowsOf(graph);
  const keys = edgeIds(graph);
  const refs = useRef(new Map<string, HTMLElement>());
  const refocus = useRef<number | null>(null);
  const idOf = (r: Row) => `${r.selection.kind}:${r.selection.id}`;
  const current = rows.findIndex((r) => r.selection.kind === selection.kind && r.selection.id === selection.id);
  const tabStop = Math.max(current, 0);

  useEffect(() => {
    if (refocus.current === null) return;
    const next = rows[Math.min(refocus.current, rows.length - 1)];
    refocus.current = null;
    if (next) refs.current.get(idOf(next))?.focus();
  });

  const move = (to: number) => {
    const row = rows[Math.max(0, Math.min(rows.length - 1, to))];
    if (!row) return;
    onSelect(row.selection);
    refs.current.get(idOf(row))?.focus();
  };
  const onKeyDown = (event: KeyboardEvent, index: number) => {
    if (event.key === 'ArrowDown') move(index + 1);
    else if (event.key === 'ArrowUp') move(index - 1);
    else if (event.key === 'Home') move(0);
    else if (event.key === 'End') move(rows.length - 1);
    else if (event.key === 'Enter' || event.key === ' ') onSelect(rows[index]?.selection ?? { kind: null, id: null });
    else if ((event.key === 'Delete' || event.key === 'Backspace') && onDelete) { refocus.current = index; onSelect(rows[index]?.selection ?? { kind: null, id: null }); onDelete(); }
    else return;
    event.preventDefault();
  };

  const label = (row: Row) => {
    if (row.selection.kind === 'edge') {
      const e = graph.edges[keys.indexOf(row.selection.id)];
      return e ? m.edge(e.event, e.to) : row.selection.id;
    }
    return m.step(row.selection.id, stepTypeLabel(graph.nodes.find((n) => n.id === row.selection.id)?.type ?? ''));
  };

  return (
    <div className="flows-list">
      <p className="hint">{m.help}</p>
      <ul role="tree" aria-label={m.label} className="flows-list-tree">
        {rows.map((row, index) => {
          const node = row.selection.kind === 'node' ? graph.nodes.find((n) => n.id === row.selection.id) : undefined;
          const count = node ? (issues?.[node.id]?.length ?? undefined) : undefined;
          return (
            <li
              key={idOf(row)}
              ref={(el) => { if (el) refs.current.set(idOf(row), el); else refs.current.delete(idOf(row)); }}
              role="treeitem"
              aria-level={row.depth + 1}
              aria-selected={index === current}
              tabIndex={index === tabStop ? 0 : -1}
              className={`flows-list-row${row.depth === 1 ? ' is-edge' : ''}${index === current ? ' is-selected' : ''}`}
              onClick={(event) => { event.stopPropagation(); onSelect(row.selection); }}
              onKeyDown={(event) => { if (event.target === event.currentTarget) onKeyDown(event, index); }}
            >
              {node ? <Icon name={kindOf(node.type).icon} /> : <Icon name="chevron-right" size="sm" />}
              <span className={node ? 'flows-list-title' : 'mono'}>{label(row)}</span>
              {graph.start === node?.id && <span className="flows-list-tag">{m.start}</span>}
              {count !== undefined && <span className="flows-list-tag">{m.issueCount(count)}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
