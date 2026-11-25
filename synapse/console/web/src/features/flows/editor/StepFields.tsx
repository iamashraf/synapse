import { useId, useState, type ReactNode } from 'react';
import type { Catalogue, FlowGraph, JsonValue, StepField } from '@/api';
import { Field, Input, Select, UntrustedText } from '@/ui';
import { messages } from '../messages';
import { asOptions, asStrings, check, controlFor, hintFor, toValue } from './fields';
import { fieldLabel } from './labels';
import { ChipsField } from './ChipsField';
import { OptionsField } from './OptionsField';
import { ToolsField } from './ToolsField';

const m = messages.editor.inspector;
type Node = FlowGraph['nodes'][number];

interface Props {
  readonly node: Node;
  readonly fields: readonly StepField[];
  readonly catalogue: Catalogue;
  readonly disabled: boolean;
  /** Id of the text that says why the panel is read only. */
  readonly reasonId?: string | undefined;
  readonly onPatch: (patch: Readonly<Record<string, JsonValue>>) => void;
}

/** The friendly label, then the raw key beside it for anyone who needs it. The key is hidden from screen readers. */
function Label({ name }: { readonly name: string }): ReactNode {
  const friendly = fieldLabel(name);
  return <>{friendly}{friendly !== name && <span className="flows-key mono" aria-hidden="true">{name}</span>}</>;
}

/** A field made of several controls: a labelled group instead of one label for one control. */
function Group({ name, children }: { readonly name: string; readonly children: ReactNode }) {
  const id = useId();
  return (
    <div className="field" role="group" aria-labelledby={id}>
      <div id={id} className="flows-group-label"><Label name={name} /></div>
      {children}
    </div>
  );
}

/** One typed control per catalogue field. Nothing the catalogue does not list gets a control. */
export function StepFields({ node, fields, catalogue, disabled, reasonId, onPatch }: Props) {
  return (
    <>
      {fields.map((field) => (
        <FieldRow key={`${node.id}:${field.name}`} draftKey={`${node.id}:${field.name}`} field={field} value={node[field.name]} agent={typeof node['agent'] === 'string' ? node['agent'] : undefined} catalogue={catalogue} disabled={disabled} reasonId={reasonId} onPatch={(value) => { onPatch({ [field.name]: value }); }} />
      ))}
    </>
  );
}

interface RowProps {
  readonly draftKey: string;
  readonly field: StepField;
  readonly value: JsonValue | undefined;
  readonly agent: string | undefined;
  readonly catalogue: Catalogue;
  readonly disabled: boolean;
  readonly reasonId: string | undefined;
  readonly onPatch: (value: JsonValue) => void;
}

/** A read-only control stays focusable and says why (aria-disabled, not native disabled); its change handlers must ignore input while `disabled`. */
export const lockProps = (c: { readonly 'aria-describedby'?: string | undefined }, disabled: boolean, reasonId: string | undefined) => ({
  ...(disabled ? { 'aria-disabled': true as const } : {}),
  'aria-describedby': [c['aria-describedby'], disabled ? reasonId : undefined].filter(Boolean).join(' ') || undefined,
});

function FieldRow({ draftKey, field, value, agent, catalogue, disabled, reasonId, onPatch }: RowProps) {
  const control = controlFor(field, value);
  const shown = typeof value === 'string' || typeof value === 'number' ? String(value) : '';
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState<string>();
  const label = <Label name={field.name} />;
  const hint = hintFor(field);
  const props = hint === undefined ? {} : { hint };

  if (control === 'hidden') return null;
  if (control === 'tools') {
    return (
      <Group name={field.name}>
        <ToolsField agentKnown={catalogue.agents.some((a) => a.id === agent)} value={asStrings(value) ?? []} agentTools={catalogue.agents.find((a) => a.id === agent)?.tools ?? []} tools={catalogue.tools} max={field.max} disabled={disabled} reasonId={reasonId} onChange={onPatch} />
      </Group>
    );
  }
  if (control === 'chips') {
    return <Group name={field.name}><ChipsField label={fieldLabel(field.name)} value={asStrings(value) ?? []} disabled={disabled} describedBy={disabled ? reasonId : undefined} onChange={onPatch} /></Group>;
  }
  if (control === 'options') {
    return <Group name={field.name}><OptionsField draftKey={draftKey} value={asOptions(value) ?? {}} field={field} disabled={disabled} reasonId={reasonId} onChange={onPatch} /></Group>;
  }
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
        {(c) => <Input {...c} {...lockProps(c, disabled, reasonId)} type="checkbox" checked={value === true} onChange={(event) => { if (!disabled) onPatch(event.target.checked); }} />}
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
            {...lockProps(c, disabled, reasonId)}
            readOnly={disabled}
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
          <Select {...c} {...lockProps(c, disabled, reasonId)} value={shown} onChange={(event) => { if (!disabled) onPatch(event.target.value === '' ? (field.required ? '' : null) : event.target.value); }}>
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
