import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import type { Catalogue, FlowGraph, JsonValue } from '@/api';
import { Icon, IconButton, Pill, Segmented, SkeletonRows, UntrustedText, stepTypeLabel } from '@/ui';
import { edgeIds, kindOf, type CanvasIssue } from '../canvas';
import { messages } from '../messages';
import { Connections } from './Connections';
import { StepFields } from './StepFields';
import type { EdgePatch, Selection } from './state';
import './Inspector.css';

const m = messages.editor.inspector;

/** Everything the inspector may change. Absent in a read-only view, so there is no mutate path. */
export interface InspectorEdit {
  readonly updateNode: (id: string, patch: Readonly<Record<string, JsonValue>>) => void;
  readonly updateEdge: (id: string, patch: EdgePatch) => void;
  readonly setStart: (id: string) => void;
  readonly remove: () => void;
  /** Delete one edge and keep its source step selected. */
  readonly removeEdge: (id: string, from: string) => void;
}

export type InspectorTab = 'parameters' | 'connections';

interface Props {
  readonly graph: FlowGraph;
  readonly catalogue: Catalogue | undefined;
  readonly selection: Selection;
  readonly select: (selection: Selection) => void;
  /** Validation issues by step or edge id. Without them no validity pill is shown. */
  readonly issues?: Readonly<Record<string, readonly CanvasIssue[]>> | undefined;
  readonly edit: InspectorEdit | undefined;
  /** Why the panel is read only. */
  readonly reason: string | undefined;
  readonly tab: InspectorTab;
  readonly onTab: (tab: InspectorTab) => void;
  /** An edge id whose Connections row takes focus. */
  readonly focusEdge?: string | undefined;
  readonly connect?: ((from: string, to: string, event: string) => void) | undefined;
  /** The step a canvas drag ended on. */
  readonly pendingTarget?: string | undefined;
}

function Validity({ issues }: { readonly issues: readonly CanvasIssue[] }) {
  if (issues.some((i) => i.severity === 'error')) return <Pill tone="danger">{m.error}</Pill>;
  return issues.length > 0 ? <Pill tone="warning">{m.warning}</Pill> : <Pill tone="verified">{m.valid}</Pill>;
}

interface MenuProps { readonly isStart: boolean; readonly why: string | undefined; readonly onStart: () => void; readonly onDelete: () => void }

/** "Step actions": Make start step and Delete step. A blocked item stays focusable and says why. */
function StepMenu({ isStart, why, onStart, onDelete }: MenuProps) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const ids = [useId(), useId()];
  const items = () => [...(root.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];
  const close = (back: boolean) => { setOpen(false); if (back) root.current?.querySelector<HTMLElement>('button')?.focus(); };
  useEffect(() => { if (open) items()[0]?.focus(); }, [open]);
  useEffect(() => {
    if (!open) return undefined;
    const away = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener('pointerdown', away);
    return () => { document.removeEventListener('pointerdown', away); };
  }, [open]);
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(true); return; }
    if (event.key === 'Tab') { setOpen(false); return; }
    const all = items();
    const at = all.indexOf(document.activeElement as HTMLElement);
    const next = event.key === 'ArrowDown' ? (at + 1) % all.length : event.key === 'ArrowUp' ? (at <= 0 ? all.length - 1 : at - 1) : undefined;
    if (next === undefined) return;
    event.preventDefault();
    all[next]?.focus();
  };
  const blockedStart = why ?? (isStart ? m.isStart : undefined);
  const blockedDelete = why ?? (isStart ? m.deleteStartReason : undefined);
  const item = (label: string, blocked: string | undefined, id: string, run: () => void, back: boolean) => (
    <>
      <button type="button" role="menuitem" tabIndex={-1} className="flows-menu-item" aria-disabled={blocked !== undefined || undefined} aria-describedby={blocked === undefined ? undefined : id} onClick={() => { if (blocked !== undefined) return; run(); close(back); }}>{label}</button>
      {blocked !== undefined && <span id={id} className="flows-menu-reason"><Icon name="lock" size="sm" /> {blocked}</span>}
    </>
  );
  return (
    <div className="flows-menu" ref={root} onKeyDown={onKeyDown}>
      <IconButton icon="chevron-down" label={m.stepActions} aria-haspopup="menu" aria-expanded={open} onClick={() => { setOpen((o) => !o); }} />
      {open && (
        <div className="flows-menu-list" role="menu" aria-label={m.stepActions}>
          {item(m.makeStart, blockedStart, ids[0] ?? '', onStart, true)}
          {item(m.deleteStep, blockedDelete, ids[1] ?? '', onDelete, false)}
        </div>
      )}
    </div>
  );
}

/** The right panel: the selected step, as Parameters or Connections, from the catalogue. An edge selection shows its source step on Connections. It edits only the graph, through `edit`. */
export function Inspector({ graph, catalogue, selection, select, issues, edit, reason, tab, onTab, focusEdge, connect, pendingTarget }: Props) {
  const reasonId = useId();
  const readOnly = edit === undefined;
  const why = readOnly ? m.readOnly(reason ?? '') : undefined;
  const note = why === undefined ? null : <p className="flows-inspector-reason" id={reasonId}><Icon name="lock" size="sm" /> {why}</p>;
  const keys = edgeIds(graph);
  const edge = selection.kind === 'edge' ? graph.edges[keys.indexOf(selection.id)] : undefined;
  const node = graph.nodes.find((n) => n.id === (selection.kind === 'node' ? selection.id : edge?.from));
  const shown = edge ? 'connections' : tab;
  const pick = (next: InspectorTab) => { if (edge) select({ kind: 'node', id: edge.from }); onTab(next); };

  let body;
  if (!catalogue) body = <SkeletonRows label={m.loading} />;
  else if (node) body = stepPanel(node, catalogue);
  else body = <p className="hint">{m.empty}</p>;

  function stepPanel(n: FlowGraph['nodes'][number], cat: Catalogue) {
    const type = cat.stepTypes.find((t) => t.type === n.type);
    const mine = issues?.[n.id];
    const isStart = graph.start === n.id;
    return (
      <>
        <header className="flows-inspector-head">
          <Icon name={kindOf(n.type).icon} />
          <div><h3 className="flows-inspector-title">{n.id}</h3><p className="flows-inspector-sub">{stepTypeLabel(n.type)}{isStart ? ` (${m.isStart})` : ''}</p></div>
          {mine && <Validity issues={mine} />}
          <StepMenu isStart={isStart} why={why} onStart={() => { edit?.setStart(n.id); }} onDelete={() => { select({ kind: 'node', id: n.id }); edit?.remove(); }} />
        </header>
        {mine && mine.length > 0 && <ul className="flows-inspector-issues" aria-label={m.issues}>{mine.map((i) => <li key={i.message}>{m.issueLine(i.severity)} <UntrustedText text={i.message} /></li>)}</ul>}
        <Segmented label={m.panel} value={shown} onChange={pick} options={[{ value: 'parameters', label: m.tabs.parameters }, { value: 'connections', label: m.tabs.connections }]} />
        {shown === 'parameters'
          ? (type ? <StepFields node={n} fields={type.fields} catalogue={cat} disabled={readOnly} reasonId={readOnly ? reasonId : undefined} onPatch={(patch) => { edit?.updateNode(n.id, patch); }} /> : <p className="hint">{m.unknownStep(n.type)}</p>)
          : <Connections key={n.id} node={n} graph={graph} catalogue={cat} edit={edit} connect={connect} reason={why} issues={issues} focusEdge={focusEdge} pendingTarget={pendingTarget} />}
      </>
    );
  }

  return (
    <aside className="flows-inspector" aria-label={m.stepLabel}>
      {note}
      {body}
    </aside>
  );
}
