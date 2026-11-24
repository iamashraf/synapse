import { useId } from 'react';
import type { Catalogue, FlowGraph, JsonValue } from '@/api';
import { Button, Icon, Pill, SkeletonRows, UntrustedText, stepTypeLabel } from '@/ui';
import { edgeIds, kindOf, type CanvasIssue } from '../canvas';
import { messages } from '../messages';
import { EdgeControls } from './EdgeControls';
import { StepFields } from './StepFields';
import type { EdgePatch, Selection } from './state';
import './Inspector.css';

const m = messages.editor.inspector;
const noEvents = { fixed: [], prefixes: [] } as const;

/** Everything the inspector may change. Absent in a read-only view, so there is no mutate path. */
export interface InspectorEdit {
  readonly updateNode: (id: string, patch: Readonly<Record<string, JsonValue>>) => void;
  readonly updateEdge: (id: string, patch: EdgePatch) => void;
  readonly setStart: (id: string) => void;
  readonly remove: () => void;
}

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
}

function Validity({ issues }: { readonly issues: readonly CanvasIssue[] }) {
  if (issues.some((i) => i.severity === 'error')) return <Pill tone="danger">{m.error}</Pill>;
  return issues.length > 0 ? <Pill tone="warning">{m.warning}</Pill> : <Pill tone="verified">{m.valid}</Pill>;
}

/** The right panel: settings of the selected step or edge, from the catalogue. It edits only the graph, through `edit`. */
export function Inspector({ graph, catalogue, selection, select, issues, edit, reason }: Props) {
  const reasonId = useId();
  const readOnly = edit === undefined;
  const why = readOnly ? m.readOnly(reason ?? '') : undefined;
  const note = why === undefined ? null : <p className="flows-inspector-reason" id={reasonId}><Icon name="lock" size="sm" /> {why}</p>;
  const keys = edgeIds(graph);
    const node = selection.kind === 'node' ? graph.nodes.find((n) => n.id === selection.id) : undefined;
  const edge = selection.kind === 'edge' ? graph.edges[keys.indexOf(selection.id)] : undefined;
  const label = edge ? m.edgeLabel : m.stepLabel;

  let body;
  if (!catalogue) body = <SkeletonRows label={m.loading} />;
  else if (node) body = stepPanel(node, catalogue);
  else if (edge && selection.id !== null) body = edgePanel(edge, selection.id, catalogue);
  else body = <p className="hint">{m.empty}</p>;

  function edgeControls(e: FlowGraph['edges'][number], id: string, cat: Catalogue) {
    const source = graph.nodes.find((n) => n.id === e.from);
    const events = cat.stepTypes.find((t) => t.type === source?.type)?.events ?? noEvents;
    const taken = new Set(graph.edges.filter((o) => o !== e && o.from === e.from).map((o) => o.event));
    return (
      <EdgeControls edge={e} events={events} taken={taken} catalogue={cat} reason={why}
        onPatch={(patch) => { edit?.updateEdge(id, patch); }} onDelete={() => { select({ kind: 'edge', id }); edit?.remove(); }} />
    );
  }

  function edgePanel(e: FlowGraph['edges'][number], id: string, cat: Catalogue) {
    return (
      <section aria-label={m.edgeTitle(e.from, e.event, e.to)}>
        <h3 className="flows-inspector-title">{m.edgeTitle(e.from, e.event, e.to)}</h3>
        <dl className="flows-inspector-kv"><dt>{m.from}</dt><dd className="mono">{e.from}</dd><dt>{m.to}</dt><dd className="mono">{e.to}</dd></dl>
        {edgeControls(e, id, cat)}
      </section>
    );
  }

  function stepPanel(n: FlowGraph['nodes'][number], cat: Catalogue) {
    const type = cat.stepTypes.find((t) => t.type === n.type);
    const mine = issues?.[n.id];
    const isStart = graph.start === n.id;
    const outgoing = graph.edges.flatMap((e, i) => { const id = keys[i]; return e.from === n.id && id !== null && id !== undefined ? [{ e, id }] : []; });
    const incoming = graph.edges.filter((e) => e.to === n.id);
    return (
      <>
        <header className="flows-inspector-head">
          <Icon name={kindOf(n.type).icon} />
          <div><h3 className="flows-inspector-title">{n.id}</h3><p className="flows-inspector-sub">{stepTypeLabel(n.type)}{isStart ? ` (${m.isStart})` : ''}</p></div>
          {mine && <Validity issues={mine} />}
        </header>
        {mine && mine.length > 0 && <ul className="flows-inspector-issues" aria-label={m.issues}>{mine.map((i) => <li key={i.message}>{m.issueLine(i.severity)} <UntrustedText text={i.message} /></li>)}</ul>}
        <h4>{m.settings}</h4>
        {type ? <StepFields node={n} fields={type.fields} catalogue={cat} disabled={readOnly} reasonId={readOnly ? reasonId : undefined} onPatch={(patch) => { edit?.updateNode(n.id, patch); }} /> : <p className="hint">{m.unknownStep(n.type)}</p>}
        <h4>{m.connections}</h4>
        <h5>{m.outgoing}</h5>
        {outgoing.length === 0 ? <p className="hint">{m.noOutgoing}</p> : outgoing.map(({ e, id }) => (
          <div key={id} role="group" aria-label={m.edgeLine(e.event, e.to)} className="flows-inspector-edge">
            <p className="flows-inspector-edge-title mono">{m.edgeLine(e.event, e.to)}</p>
            {edgeControls(e, id, cat)}
          </div>
        ))}
        <h5>{m.incoming}</h5>
        {incoming.length === 0 ? <p className="hint">{m.noIncoming}</p> : <ul className="flows-inspector-in">{incoming.map((e) => <li key={`${e.from}:${e.event}`} className="mono">{m.lineIn(e.event, e.from)}</li>)}</ul>}
        <div className="flows-inspector-actions">
          <Button size="sm" {...(why !== undefined ? { disabledReason: why } : isStart ? { disabledReason: m.isStart } : {})} onClick={() => { edit?.setStart(n.id); }}>{m.makeStart}</Button>
          <Button variant="danger" size="sm" icon="trash" {...(why !== undefined ? { disabledReason: why } : isStart ? { disabledReason: m.deleteStartReason } : {})} onClick={() => { edit?.remove(); }}>{m.deleteStep}</Button>
        </div>
      </>
    );
  }

  return (
    <aside className="flows-inspector" aria-label={label}>
      {note}
      {body}
    </aside>
  );
}
