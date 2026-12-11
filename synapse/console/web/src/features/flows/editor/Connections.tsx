import { useEffect, useRef, useState } from 'react';
import type { Catalogue, FlowGraph } from '@/api';
import { Button, Field, Input, Select } from '@/ui';
import { edgeIds } from '../canvas';
import { eventLabel } from './labels';
import { messages } from '../messages';
import { EdgeControls } from './EdgeControls';
import { routesOf, setsOf, stateOf } from './flowState';
import { issueSentence, type PathIssue } from './issueText';
import { SetWhen } from './SetWhen';
import type { InspectorEdit } from './Inspector';
import { MAX_EVENTS } from './state';

const m = messages.editor.inspector;
const CUSTOM = '\u0000custom';
const OVER_LIMIT = 'over_limit';
const noEvents: { readonly fixed: readonly string[]; readonly prefixes: readonly string[] } = { fixed: [], prefixes: [] };

interface Props {
  readonly node: FlowGraph['nodes'][number];
  readonly graph: FlowGraph;
  readonly catalogue: Catalogue;
  readonly edit: InspectorEdit | undefined;
  /** Absent when read only: no Add connection. */
  readonly connect: ((from: string, to: string, event: string) => void) | undefined;
  readonly reason: string | undefined;
  readonly issues: Readonly<Record<string, readonly PathIssue[]>> | undefined;
  /** An edge id whose row takes focus. */
  readonly focusEdge: string | undefined;
  /** The step a canvas drag ended on: opens the form with it as the target. */
  readonly pendingTarget: string | undefined;
}

/** The outgoing edges of one step as rows, the steps that lead here, and the form that adds an edge. The caller always names the event. */
export function Connections({ node, graph, catalogue, edit, connect, reason, issues, focusEdge, pendingTarget }: Props) {
  const keys = edgeIds(graph);
  const listed = catalogue.stepTypes.find((t) => t.type === node.type)?.events ?? noEvents;
  // over_limit is an optional agent edge the catalogue does not list as a required event.
  const events = node.type === 'agent' && !listed.fixed.includes(OVER_LIMIT) ? { ...listed, fixed: [...listed.fixed, OVER_LIMIT] } : listed;
  const outgoing = graph.edges.flatMap((e, i) => { const id = keys[i]; return e.from === node.id && id !== null && id !== undefined ? [{ e, id }] : []; });
  const incoming = graph.edges.filter((e) => e.to === node.id);
  const steps = graph.nodes.map((n) => n.id);
  const [adding, setAdding] = useState(pendingTarget !== undefined);
  // The editor hands the dragged target over once and then forgets it: keep it here for the form.
  const [target, setTarget] = useState(pendingTarget);
  const add = useRef<HTMLButtonElement>(null);
  const refocus = useRef(false);
  // Bumped by a delete so the next row starts clean instead of inheriting the deleted row's draft. Rows are keyed by position, which survives event and target edits (focus stays).
  const [deleted, setDeleted] = useState(0);
  const [seen, setSeen] = useState(pendingTarget);
  // Set and routes show once the flow has a key, or where the step already has some: a plain flow's rows stay as they were.
  const typed = Object.keys(stateOf(graph)).length > 0;
  const stepIssues = issues?.[node.id] ?? [];
  if (pendingTarget !== seen) {
    setSeen(pendingTarget);
    if (pendingTarget !== undefined) { setTarget(pendingTarget); setAdding(true); }
  }
  // A deleted row's button is gone: park focus on Add connection so it never falls to the page body.
  useEffect(() => { if (refocus.current) { refocus.current = false; add.current?.focus(); } });

  return (
    <div className="flows-connections">
      {outgoing.length === 0 && <p className="hint">{m.noOutgoing}</p>}
      {outgoing.map(({ e, id }, index) => (
        <EdgeControls
          key={`${String(deleted)}:${String(index)}`}
          edge={e}
          events={events}
          taken={new Set(graph.edges.filter((o) => o !== e && o.from === e.from).map((o) => o.event))}
          catalogue={catalogue}
          steps={steps}
          reason={reason}
          issues={issues?.[id]?.map((i) => ({ ...i, message: issueSentence(i, graph) }))}
          focus={focusEdge === id}
          onPatch={(patch) => { edit?.updateEdge(id, patch); }}
          onDelete={() => { refocus.current = true; setDeleted((n) => n + 1); edit?.removeEdge(id, node.id); }}
          extra={(typed || e.event in setsOf(node) || e.event in routesOf(node)) && (
            <SetWhen node={node} event={e.event} target={e.to} graph={graph} disabled={edit === undefined || reason !== undefined} issues={stepIssues} onPatch={(patch) => { edit?.updateNode(node.id, patch); }} onDeclare={(next, notice) => { edit?.editGraph(next, notice); }} />
          )}
        />
      ))}
      {connect && (adding
        ? (
          <ConnectForm
            key={target ?? ''}
            graph={graph}
            from={node.id}
            events={events}
            catalogue={catalogue}
            initialTo={target}
            onAdd={(to, event) => { connect(node.id, to, event); setAdding(false); }}
            onCancel={() => { setAdding(false); refocus.current = true; }}
          />
        )
        : <Button ref={add} size="sm" icon="plus" onClick={() => { setTarget(undefined); setAdding(true); }}>{m.addConnection}</Button>)}
      <div role="group" aria-label={m.comesFrom}>
        <h5>{m.comesFrom}</h5>
        {incoming.length === 0 ? <p className="hint">{m.noIncoming}</p> : <ul className="flows-inspector-in">{incoming.map((e) => <li key={`${e.from}:${e.event}`} className="mono">{m.lineIn(e.event, e.from)}</li>)}</ul>}
      </div>
    </div>
  );
}

interface FormProps {
  readonly graph: FlowGraph;
  readonly from: string;
  readonly events: { readonly fixed: readonly string[]; readonly prefixes: readonly string[] };
  readonly catalogue: Catalogue;
  readonly initialTo: string | undefined;
  readonly onAdd: (to: string, event: string) => void;
  readonly onCancel: () => void;
}

function ConnectForm({ graph, from, events, catalogue, initialTo, onAdd, onCancel }: FormProps) {
  const taken = new Set(graph.edges.filter((e) => e.from === from).map((e) => e.event));
  const free = events.fixed.filter((e) => !taken.has(e));
  const [to, setTo] = useState(initialTo ?? graph.nodes.find((n) => n.id !== from)?.id ?? from);
  const [event, setEvent] = useState(free[0] ?? (events.prefixes.length > 0 ? CUSTOM : ''));
  const [other, setOther] = useState('');
  const [error, setError] = useState<string>();
  const first = useRef<HTMLButtonElement>(null);
  const eventSelect = useRef<HTMLButtonElement>(null);
  // From a canvas drag the target is known: the next thing to choose is the event. Otherwise start at the target.
  useEffect(() => { (initialTo === undefined ? first : eventSelect).current?.focus(); }, [initialTo]);
  const custom = event === CUSTOM;
  const chosen = custom ? other : event;
  const needed = custom ? m.typeEvent : m.noFree;
  const full = taken.size >= MAX_EVENTS;
  const submit = () => {
    const problem = full ? m.tooManyEvents(MAX_EVENTS) : chosen === '' ? needed : custom && !events.prefixes.some((p) => chosen.startsWith(p) && chosen.length > p.length) ? m.eventPrefixError(events.prefixes) : taken.has(chosen) ? m.eventTaken : undefined;
    setError(problem);
    if (problem === undefined) onAdd(to, chosen);
  };
  return (
    <form className="flows-conn-form" aria-label={m.connectTitle} onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <Field label={m.target}>{(c) => <Select {...c} ref={first} value={to} options={graph.nodes.map((n) => ({ value: n.id, label: n.id }))} onValueChange={setTo} />}</Field>
      <Field label={m.event} {...(!custom && error !== undefined ? { error } : {})}>
        {(c) => (
          <Select
            {...c}
            ref={eventSelect}
            value={event}
            options={[...free.map((v) => ({ value: v, label: eventLabel(v, catalogue) })), ...(events.prefixes.length > 0 ? [{ value: CUSTOM, label: m.eventCustom }] : [])]}
            onValueChange={(v) => { setEvent(v); setError(undefined); }}
          />
        )}
      </Field>
      {!custom && event !== '' && eventLabel(event, catalogue) !== event && <span className="flows-key mono" aria-hidden="true">{event}</span>}
      {event === OVER_LIMIT && <p className="hint">{m.overLimitHint}</p>}
      {custom && (
        <Field label={m.eventCustom} hint={m.eventPrefix(events.prefixes)} {...(error !== undefined ? { error } : {})}>
          {(c) => <Input {...c} value={other} onChange={(e) => { setOther(e.target.value); setError(undefined); }} />}
        </Field>
      )}
      <div className="flows-conn-actions">
        <Button type="submit" size="sm" variant="primary" {...(chosen === '' ? { disabledReason: needed } : {})}>{m.addConnection}</Button>
        <Button size="sm" variant="quiet" onClick={onCancel}>{m.cancel}</Button>
      </div>
    </form>
  );
}
