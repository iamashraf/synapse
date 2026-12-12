import { useId, useState } from 'react';
import { Segmented, Select } from '@/ui';
import { messages } from '../messages';
import { fits, type StateValue as Value, type StateVar } from './flowState';

const m = messages.editor.flowState;

interface Props {
  readonly v: StateVar;
  readonly value: Value | undefined;
  /** The accessible name, as a sentence ("Route 1, value"). */
  readonly label: string;
  readonly disabled?: boolean;
  readonly describedBy?: string | undefined;
  readonly invalid?: boolean;
  readonly onChange: (value: Value) => void;
}

/** A value of a declared key, by its type: Yes/No, a whole number, an id or one of the list. Nothing is typed as JSON. */
export function StateValue({ v, value, label, disabled = false, describedBy, invalid = false, onChange }: Props) {
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState<string>();
  const errorId = useId();
  if (v.type === 'bool') {
    return <Segmented label={label} value={value === true ? 'yes' : 'no'} options={[{ value: 'yes', label: m.yes, ...(disabled ? { disabled } : {}) }, { value: 'no', label: m.no, ...(disabled ? { disabled } : {}) }]} onChange={(next) => { onChange(next === 'yes'); }} />;
  }
  if (v.type === 'enum') {
    const values = v.values ?? [];
    const known = typeof value === 'string' && values.includes(value);
    return (
      <Select
        aria-label={label}
        aria-describedby={describedBy}
        {...(invalid ? { 'aria-invalid': true as const } : {})}
        {...(disabled ? { 'aria-disabled': true as const } : {})}
        value={known ? value : ''}
        options={[...(known ? [] : [{ value: '', label: values.length === 0 ? m.noValues : String(value ?? '') }]), ...values.map((x) => ({ value: x, label: x }))]}
        onValueChange={(next) => { if (!disabled && next !== '') onChange(next); }}
      />
    );
  }
  const text = draft ?? (value === undefined ? '' : String(value));
  const commit = () => {
    if (draft === null) return;
    const next = v.type === 'int' ? Number(draft) : draft.trim();
    const ok = (v.type === 'int' ? /^-?\d+$/.test(draft.trim()) : true) && fits(v, next);
    setError(ok ? undefined : v.type === 'int' ? m.value.int : m.value.str);
    if (!ok) return;
    setDraft(null);
    if (next !== value) onChange(next);
  };
  return (
    <>
      <input
        aria-label={label}
        className={v.type === 'str' ? 'in mono' : 'in'}
        {...(v.type === 'int' ? { inputMode: 'numeric' as const } : {})}
        readOnly={disabled}
        {...(disabled ? { 'aria-disabled': true as const } : {})}
        aria-invalid={invalid || error !== undefined ? true : undefined}
        aria-describedby={[describedBy, error === undefined ? undefined : errorId].filter(Boolean).join(' ') || undefined}
        value={text}
        onChange={(event) => { setDraft(event.target.value); setError(undefined); }}
        onBlur={commit}
        onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); commit(); } }}
      />
      {error !== undefined && <span className="err" id={errorId}>{error}</span>}
    </>
  );
}
