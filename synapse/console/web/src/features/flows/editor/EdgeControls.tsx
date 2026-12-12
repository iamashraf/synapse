import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import type { Catalogue, FlowEdge } from '@/api';
import { Button, Field, Input, Pill, Select, UntrustedText } from '@/ui';
import type { CanvasIssue } from '../canvas';
import { messages } from '../messages';
import { eventLabel } from './labels';
import type { EdgePatch } from './state';
import { lockProps } from './StepFields';

const m = messages.editor.inspector;
const CUSTOM = '\u0000custom';

interface Props {
  readonly edge: FlowEdge;
  readonly events: { readonly fixed: readonly string[]; readonly prefixes: readonly string[] };
  /** Events the other edges of this source already use. */
  readonly taken: ReadonlySet<string>;
  readonly catalogue: Catalogue;
  /** Ids of every step the edge may go to. */
  readonly steps: readonly string[];
  /** Why every control is disabled; undefined when editing is allowed. */
  readonly reason: string | undefined;
  /** Issues of this edge (an issue with an event lands here). */
  readonly issues: readonly CanvasIssue[] | undefined;
  /** Take focus once, when the row appears (an edge was selected). */
  readonly focus: boolean;
  readonly onPatch: (patch: EdgePatch) => void;
  readonly onDelete: () => void;
  /** Set and routes of this event (flow state), under the row's own controls. */
  readonly extra?: ReactNode;
}

/** One outgoing edge as a compact row: the event, where it goes, what the caller hears, delete. The event is a catalogue event, or a prefix plus a suffix when the catalogue lists prefixes. */
export function EdgeControls({ edge, events, taken, catalogue, steps, reason, issues, focus, onPatch, onDelete, extra }: Props) {
  const { fixed, prefixes } = events;
  const disabled = reason !== undefined;
  const reasonId = useId();
  const root = useRef<HTMLDivElement>(null);
  const [custom, setCustom] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState<string>();
  const line = catalogue.lines.find((l) => l.id === edge.line);
  const offList = !fixed.includes(edge.event);
  useEffect(() => { if (focus) root.current?.focus(); }, [focus]);

  const commit = () => {
    if (draft === null) return;
    const problem = !prefixes.some((p) => draft.startsWith(p) && draft.length > p.length) ? m.eventPrefixError(prefixes) : taken.has(draft) ? m.eventTaken : undefined;
    setError(problem);
    if (problem !== undefined) return;
    setDraft(null);
    setCustom(false);
    if (draft !== edge.event) onPatch({ event: draft });
  };

  return (
    <div ref={root} role="group" aria-label={m.edgeLine(edge.event, edge.to)} tabIndex={-1} className={`flows-conn${issues?.some((i) => i.severity === 'error') ? ' is-error' : ''}`}>
      {disabled && <span id={reasonId} className="sr">{reason}</span>}
      <div className="flows-conn-top">
        <Select
          aria-label={m.event}
          {...lockProps({}, disabled, reasonId)}
          value={custom ? CUSTOM : edge.event}
          options={[
            ...(offList ? [{ value: edge.event, label: eventLabel(edge.event, catalogue) }] : []),
            ...fixed.map((e) => ({ value: e, label: eventLabel(e, catalogue), disabled: e !== edge.event && taken.has(e) })),
            ...(prefixes.length > 0 ? [{ value: CUSTOM, label: m.eventCustom }] : []),
          ]}
          onValueChange={(v) => {
            if (disabled) return;
            if (v === CUSTOM) { setCustom(true); setDraft(offList ? edge.event : ''); return; }
            setCustom(false); setError(undefined); setDraft(null);
            onPatch({ event: v });
          }}
        />
        {eventLabel(edge.event, catalogue) !== edge.event && <span className="flows-key mono" aria-hidden="true">{edge.event}</span>}
        <Button variant="danger" size="sm" icon="trash" aria-label={m.deleteEdge(edge.event, edge.to)} {...(reason === undefined ? {} : { disabledReason: reason, reasonAs: 'tooltip' as const })} onClick={onDelete}>
          {m.delete}
        </Button>
      </div>
      {edge.event === 'over_limit' && <p className="hint">{m.overLimitHint}</p>}
      {custom && (
        <Field label={m.eventCustom} hint={m.eventPrefix(prefixes)} {...(error === undefined ? {} : { error })}>
          {(c) => <Input {...c} {...lockProps(c, disabled, reasonId)} readOnly={disabled} value={draft ?? edge.event} onChange={(event) => { setDraft(event.target.value); setError(undefined); }} onBlur={commit} />}
        </Field>
      )}
      <Field label={m.goesTo}>
        {(c) => (
          <Select
            {...c}
            {...lockProps(c, disabled, reasonId)}
            value={edge.to}
            options={[...(steps.includes(edge.to) ? [] : [edge.to]), ...steps].map((id) => ({ value: id, label: id }))}
            onValueChange={(v) => { if (!disabled) onPatch({ to: v }); }}
          />
        )}
      </Field>
      <Field label={m.says}>
        {(c) => (
          <>
            <Select
              {...c}
              {...lockProps(c, disabled, reasonId)}
              value={edge.line ?? ''}
              options={[
                { value: '', label: m.saysNothing },
                ...(edge.line !== undefined && line === undefined ? [{ value: edge.line, label: m.lineGone(edge.line) }] : []),
                ...catalogue.lines.map((l) => ({ value: l.id, label: l.label })),
              ]}
              onValueChange={(v) => { if (!disabled) onPatch({ line: v === '' ? null : v }); }}
            />
            {line?.text !== undefined && <span className="flows-inspector-fixed"><span className="sr">{m.fixedLine}: </span><UntrustedText text={line.text} /></span>}
          </>
        )}
      </Field>
      {extra}
      {issues && issues.length > 0 && (
        <ul className="flows-conn-issues">
          {issues.map((i, n) => <li key={`${String(n)}:${i.message}`}><Pill tone={i.severity === 'error' ? 'danger' : 'warning'}>{messages.editor.problems.severity[i.severity]}</Pill> <UntrustedText text={i.message} /></li>)}
        </ul>
      )}
    </div>
  );
}
