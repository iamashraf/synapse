import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import type { Catalogue, FlowGraph } from '@/api';
import { Button, Field, Icon, Select, stepTypeLabel } from '@/ui';
import { edgeIds, kindOf, type CanvasIssue } from '../canvas';
import { messages } from '../messages';
import type { Selection } from './state';
import './StepList.css';

const m = messages.editor.list;

interface Props {
  readonly graph: FlowGraph;
  readonly catalogue: Catalogue | undefined;
  readonly selection: Selection;
  readonly onSelect: (selection: Selection) => void;
  /** Absent when read only: no Delete key, no Connect form. */
  readonly onDelete?: (() => void) | undefined;
  readonly onConnect?: ((from: string, to: string, event: string) => void) | undefined;
  readonly issues?: Readonly<Record<string, readonly CanvasIssue[]>> | undefined;
}

interface Row { readonly selection: Selection & { readonly id: string }; readonly depth: number }

/** Steps in graph order (start first, then breadth first, unreachable last), each followed by its outgoing edges. */
function rowsOf(graph: FlowGraph): Row[] {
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
export function StepList({ graph, catalogue, selection, onSelect, onDelete, onConnect, issues }: Props) {
  const rows = rowsOf(graph);
  const keys = edgeIds(graph);
  const refs = useRef(new Map<string, HTMLElement>());
  const refocus = useRef<number | null>(null);
  const [connecting, setConnecting] = useState(false);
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
  const selected = selection.kind === 'node' ? graph.nodes.find((n) => n.id === selection.id) : undefined;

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
      {onConnect && selected && catalogue && (
        connecting
          ? <ConnectForm key={selected.id} graph={graph} from={selected.id} catalogue={catalogue} onAdd={(to, event) => { onConnect(selected.id, to, event); setConnecting(false); }} onCancel={() => { setConnecting(false); }} />
          : <Button size="sm" icon="plus" onClick={() => { setConnecting(true); }}>{m.connect}</Button>
      )}
    </div>
  );
}

interface FormProps { readonly graph: FlowGraph; readonly from: string; readonly catalogue: Catalogue; readonly onAdd: (to: string, event: string) => void; readonly onCancel: () => void }

function ConnectForm({ graph, from, catalogue, onAdd, onCancel }: FormProps) {
  const type = graph.nodes.find((n) => n.id === from)?.type;
  const taken = new Set(graph.edges.filter((e) => e.from === from).map((e) => e.event));
  const free = (catalogue.stepTypes.find((t) => t.type === type)?.events.fixed ?? []).filter((e) => !taken.has(e));
  const [to, setTo] = useState(graph.nodes.find((n) => n.id !== from)?.id ?? '');
  const [event, setEvent] = useState(free[0] ?? '');
  const ready = to !== '' && event !== '';
  return (
    <form className="flows-list-form" aria-label={m.connectTitle} onSubmit={(e) => { e.preventDefault(); if (ready) onAdd(to, event); }}>
      <Field label={m.target}>{(c) => <Select {...c} value={to} onChange={(e) => { setTo(e.target.value); }}>{graph.nodes.map((n) => <option key={n.id} value={n.id}>{n.id}</option>)}</Select>}</Field>
      <Field label={m.event} {...(free.length === 0 ? { error: m.noFree } : {})}>
        {(c) => <Select {...c} value={event} onChange={(e) => { setEvent(e.target.value); }}>{free.map((v) => <option key={v} value={v}>{v}</option>)}</Select>}
      </Field>
      <Button type="submit" size="sm" variant="primary" {...(ready ? {} : { disabledReason: m.noFree })}>{m.add}</Button>
      <Button size="sm" variant="quiet" onClick={onCancel}>{m.cancel}</Button>
    </form>
  );
}
