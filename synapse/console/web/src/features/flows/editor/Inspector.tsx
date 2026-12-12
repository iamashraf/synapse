import { useId } from 'react';
import type { Catalogue, FlowGraph, JsonValue } from '@/api';
import { Icon, Pill, TabBar, tabId, SkeletonRows, UntrustedText, stepTypeLabel, useSlots } from '@/ui';
import { edgeIds, kindOf } from '../canvas';
import { messages } from '../messages';
import { CallFields } from './CallFields';
import { Connections } from './Connections';
import { issueSentence, type PathIssue } from './issueText';
import { StepFields } from './StepFields';
import { StepMenu } from './StepMenu';
import type { EdgePatch, Selection } from './state';
import './Inspector.css';

const m = messages.editor.inspector;

/** Everything the inspector may change. Absent in a read-only view, so there is no mutate path. */
export interface InspectorEdit {
  readonly updateNode: (id: string, patch: Readonly<Record<string, JsonValue>>) => void;
  readonly editGraph: (graph: FlowGraph, notice: string | null) => void;
  readonly updateEdge: (id: string, patch: EdgePatch) => void;
  readonly setStart: (id: string) => void;
  readonly remove: () => void;
  /** Delete one edge and keep its source step selected. */
  readonly removeEdge: (id: string, from: string) => void;
}

export type InspectorTab = 'parameters' | 'connections' | 'insights';

interface Props {
  readonly graph: FlowGraph;
  readonly catalogue: Catalogue | undefined;
  readonly selection: Selection;
  readonly select: (selection: Selection) => void;
  /** Validation issues by step or edge id. Without them no validity pill is shown. */
  readonly issues?: Readonly<Record<string, readonly PathIssue[]>> | undefined;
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

function Validity({ issues }: { readonly issues: readonly PathIssue[] }) {
  if (issues.some((i) => i.severity === 'error')) return <Pill tone="danger">{m.error}</Pill>;
  return issues.length > 0 ? <Pill tone="warning">{m.warning}</Pill> : <Pill tone="verified">{m.valid}</Pill>;
}

/** The right panel: the selected step, as Parameters or Connections, from the catalogue. An edge selection shows its source step on Connections. It edits only the graph, through `edit`. */
export function Inspector({ graph, catalogue, selection, select, issues, edit, reason, tab, onTab, focusEdge, connect, pendingTarget }: Props) {
  const reasonId = useId();
  const panelId = useId();
  const { agentInsights } = useSlots();
  const readOnly = edit === undefined;
  const why = readOnly ? m.readOnly(reason ?? '') : undefined;
  // Screen readers only: the editor's pill and strip already show it, but the locked controls point here.
  const note = why === undefined ? null : <p className="sr" id={reasonId}>{why}</p>;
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
    // The Results tab is for an agent step only, and only once it names an agent.
    const named = agentInsights !== undefined && n.type === 'agent' && typeof n['agent'] === 'string' && n['agent'] !== '' ? n['agent'] : undefined;
    const showing = shown === 'insights' && named === undefined ? 'parameters' : shown;
    return (
      <>
        <header className="flows-inspector-head">
          <Icon name={kindOf(n.type).icon} />
          <div><p className="flows-inspector-title">{n.id}</p><p className="flows-inspector-sub">{stepTypeLabel(n.type)}{isStart ? ` (${m.isStart})` : ''}</p></div>
          {mine && <Validity issues={mine} />}
          <StepMenu isStart={isStart} why={why} onStart={() => { edit?.setStart(n.id); }} onDelete={() => { select({ kind: 'node', id: n.id }); edit?.remove(); }} />
        </header>
        {mine && mine.length > 0 && <ul className="flows-inspector-issues" aria-label={m.issues}>{mine.map((i, n) => <li key={`${i.code}:${String(n)}`}>{m.issueLine(i.severity)} <UntrustedText text={issueSentence(i, graph)} /></li>)}</ul>}
        <TabBar panelId={panelId} label={m.panel} value={showing} onChange={pick} options={[{ value: 'parameters', label: m.tabs.parameters }, { value: 'connections', label: m.tabs.connections }, ...(named === undefined ? [] : [{ value: 'insights' as const, label: m.tabs.insights }])]} />
        <div role="tabpanel" id={panelId} aria-labelledby={tabId(panelId, showing)}>
          {showing === 'parameters'
            ? (type ? (
              <>
                {n.type === 'call' && <CallFields node={n} graph={graph} disabled={readOnly} reasonId={readOnly ? reasonId : undefined} issues={mine ?? []} onPatch={(patch) => { edit?.updateNode(n.id, patch); }} />}
                <StepFields node={n} fields={n.type === 'call' ? type.fields.filter((f) => f.name !== 'flow' && f.name !== 'carry') : type.fields} catalogue={cat} disabled={readOnly} reasonId={readOnly ? reasonId : undefined} onPatch={(patch) => { edit?.updateNode(n.id, patch); }} />
              </>
            ) : <p className="hint">{m.unknownStep(n.type)}</p>)
            : showing === 'insights' && named !== undefined
              ? agentInsights?.(named)
              : <Connections key={n.id} node={n} graph={graph} catalogue={cat} edit={edit} connect={connect} reason={why} issues={issues} focusEdge={focusEdge} pendingTarget={pendingTarget} />}
        </div>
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
