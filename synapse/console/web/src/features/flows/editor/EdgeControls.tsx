import { useState } from 'react';
import type { Catalogue, FlowEdge } from '@/api';
import { Button, Field, Input, Select, UntrustedText } from '@/ui';
import { messages } from '../messages';
import type { EdgePatch } from './state';

const m = messages.editor.inspector;
const CUSTOM = '\u0000custom';

interface Props {
  readonly edge: FlowEdge;
  readonly events: { readonly fixed: readonly string[]; readonly prefixes: readonly string[] };
  /** Events the other edges of this source already use. */
  readonly taken: ReadonlySet<string>;
  readonly catalogue: Catalogue;
  /** Why every control is disabled; undefined when editing is allowed. */
  readonly reason: string | undefined;
  readonly onPatch: (patch: EdgePatch) => void;
  readonly onDelete: () => void;
}

/** Event, line and delete for one edge. The event is a catalogue event, or a prefix plus a suffix when the catalogue lists prefixes. */
export function EdgeControls({ edge, events, taken, catalogue, reason, onPatch, onDelete }: Props) {
  const { fixed, prefixes } = events;
  const disabled = reason !== undefined;
  const [custom, setCustom] = useState(prefixes.length > 0 && !fixed.includes(edge.event));
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState<string>();
  const line = catalogue.lines.find((l) => l.id === edge.line);
  const offList = !fixed.includes(edge.event) && !custom;

  const commit = () => {
    if (draft === null) return;
    const problem = !prefixes.some((p) => draft.startsWith(p) && draft.length > p.length) ? m.eventPrefixError(prefixes) : taken.has(draft) ? m.eventTaken : undefined;
    setError(problem);
    if (problem !== undefined) return;
    setDraft(null);
    if (draft !== edge.event) onPatch({ event: draft });
  };

  return (
    <>
      <Field label={m.event}>
        {(c) => (
          <Select
            {...c}
            disabled={disabled}
            value={custom ? CUSTOM : edge.event}
            onChange={(event) => {
              if (event.target.value === CUSTOM) { setCustom(true); setDraft(fixed.includes(edge.event) ? '' : edge.event); return; }
              setCustom(false); setError(undefined); setDraft(null);
              onPatch({ event: event.target.value });
            }}
          >
            {offList && <option value={edge.event}>{edge.event}</option>}
            {fixed.map((e) => <option key={e} value={e} disabled={e !== edge.event && taken.has(e)}>{e}</option>)}
            {prefixes.length > 0 && <option value={CUSTOM}>{m.eventCustom}</option>}
          </Select>
        )}
      </Field>
      {custom && (
        <Field label={m.eventCustom} hint={m.eventPrefix(prefixes)} {...(error === undefined ? {} : { error })}>
          {(c) => <Input {...c} disabled={disabled} value={draft ?? edge.event} onChange={(event) => { setDraft(event.target.value); setError(undefined); }} onBlur={commit} />}
        </Field>
      )}
      <Field label={m.line}>
        {(c) => (
          <>
            <Select {...c} disabled={disabled} value={edge.line ?? ''} onChange={(event) => { onPatch({ line: event.target.value === '' ? null : event.target.value }); }}>
              <option value="">{m.noLine}</option>
              {edge.line !== undefined && line === undefined && <option value={edge.line}>{m.lineGone(edge.line)}</option>}
              {catalogue.lines.map((l) => <option key={l.id} value={l.id}>{l.label}</option>)}
            </Select>
            {line?.text !== undefined && <span className="flows-inspector-fixed"><span className="sr">{m.fixedLine}: </span><UntrustedText text={line.text} /></span>}
          </>
        )}
      </Field>
      <Button variant="danger" size="sm" icon="trash" aria-label={m.deleteEdge(edge.event, edge.to)} {...(reason === undefined ? {} : { disabledReason: reason })} onClick={onDelete}>
        {m.delete}
      </Button>
    </>
  );
}
