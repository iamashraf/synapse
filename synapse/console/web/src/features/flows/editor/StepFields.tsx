import { useState } from 'react';
import type { Catalogue, FlowGraph, JsonValue, StepField } from '@/api';
import { Field, Input, Select, UntrustedText } from '@/ui';
import { messages } from '../messages';
import { check, controlFor, hintFor, toValue } from './fields';

const m = messages.editor.inspector;
type Node = FlowGraph['nodes'][number];

interface Props {
  readonly node: Node;
  readonly fields: readonly StepField[];
  readonly catalogue: Catalogue;
  readonly disabled: boolean;
  readonly onPatch: (patch: Readonly<Record<string, JsonValue>>) => void;
}

/** One typed control per catalogue field. Nothing the catalogue does not list gets a control. */
export function StepFields({ node, fields, catalogue, disabled, onPatch }: Props) {
  return (
    <>
      {fields.map((field) => (
        <FieldRow key={`${node.id}:${field.name}`} field={field} value={node[field.name]} catalogue={catalogue} disabled={disabled} onPatch={(value) => { onPatch({ [field.name]: value }); }} />
      ))}
    </>
  );
}

interface RowProps {
  readonly field: StepField;
  readonly value: JsonValue | undefined;
  readonly catalogue: Catalogue;
  readonly disabled: boolean;
  readonly onPatch: (value: JsonValue) => void;
}

function FieldRow({ field, value, catalogue, disabled, onPatch }: RowProps) {
  const control = controlFor(field);
  const shown = typeof value === 'string' || typeof value === 'number' ? String(value) : '';
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState<string>();
  const label = field.name;
  const hint = hintFor(field);
  const props = hint === undefined ? {} : { hint };

  if (control === 'json') {
    return (
      <Field label={label} hint={m.unknownKind(field.kind)}>
        {(c) => <Input {...c} readOnly value={value === undefined ? '' : JSON.stringify(value)} />}
      </Field>
    );
  }
  if (control === 'bool') {
    return (
      <Field label={label}>
        {(c) => <Input {...c} type="checkbox" disabled={disabled} checked={value === true} onChange={(event) => { onPatch(event.target.checked); }} />}
      </Field>
    );
  }
  if (control === 'text' || control === 'number') {
    const commit = () => {
      if (draft === null) return;
      const problem = check(field, draft);
      setError(problem ?? undefined);
      if (problem !== null) return;
      setDraft(null);
      if (draft !== shown) onPatch(toValue(field, draft));
    };
    return (
      <Field label={label} {...props} {...(error === undefined ? {} : { error })}>
        {(c) => (
          <Input
            {...c}
            disabled={disabled}
            value={draft ?? shown}
            {...(control === 'number' ? { inputMode: 'numeric' as const } : {})}
            onChange={(event) => { setDraft(event.target.value); setError(undefined); }}
            onBlur={commit}
          />
        )}
      </Field>
    );
  }
  const options = selectOptions(control, field, catalogue);
  const line = control === 'line' ? catalogue.lines.find((l) => l.id === shown) : undefined;
  const tool = field.name === 'tool' ? catalogue.tools.find((t) => t.name === shown) : undefined;
  const known = options.some((o) => o.value === shown);
  return (
    <Field label={label} {...(tool?.stateChanging === true ? { hint: m.stateChanging } : {})}>
      {(c) => (
        <>
          <Select {...c} disabled={disabled} value={shown} onChange={(event) => { onPatch(event.target.value === '' ? (field.required ? '' : null) : event.target.value); }}>
            {(!field.required || shown === '') && <option value="">{field.required ? m.choose : m.none}</option>}
            {!known && shown !== '' && <option value={shown}>{m.lineGone(shown)}</option>}
            {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </Select>
          {line?.text !== undefined && (
            <span className="flows-inspector-fixed"><span className="sr">{m.fixedLine}: </span><UntrustedText text={line.text} /></span>
          )}
        </>
      )}
    </Field>
  );
}

function selectOptions(control: string, field: StepField, catalogue: Catalogue): readonly { readonly value: string; readonly label: string }[] {
  if (control === 'line') return catalogue.lines.map((l) => ({ value: l.id, label: l.label }));
  if (control === 'tool') return catalogue.tools.map((t) => ({ value: t.name, label: t.label }));
  if (control === 'agent') return catalogue.agents.map((a) => ({ value: a.id, label: a.label }));
  return (field.options ?? []).map((o) => ({ value: o, label: o }));
}
