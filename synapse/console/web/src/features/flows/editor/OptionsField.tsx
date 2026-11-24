import { useState } from 'react';
import type { StepField } from '@/api';
import { Button, IconButton, Input } from '@/ui';
import { messages } from '../messages';
import { checkOptions, hasDuplicate } from './fields';
import { ChipsField } from './ChipsField';

const m = messages.editor.inspector;

interface Row { readonly label: string; readonly phrases: readonly string[] }

const toRecord = (rows: readonly Row[]): Record<string, string[]> => Object.fromEntries(rows.map((r) => [r.label.trim(), [...r.phrases]]));

function problemWith(rows: readonly Row[], field: StepField): string | null {
  if (rows.some((r) => r.label.trim() === '')) return m.optionNoLabel;
  if (hasDuplicate(rows.map((r) => r.label))) return m.optionDuplicate;
  return checkOptions(toRecord(rows), field);
}

/** Options as rows: a label and the phrases that pick it. Edits stay a draft until the whole set is valid, then it is written. */
export function OptionsField({ value, field, disabled, onChange }: { readonly value: Readonly<Record<string, readonly string[]>>; readonly field: StepField; readonly disabled: boolean; readonly onChange: (next: Record<string, string[]>) => void }) {
  const [draft, setDraft] = useState<readonly Row[] | null>(null);
  const [error, setError] = useState<string>();
  const [added, setAdded] = useState(false);
  const rows = draft ?? Object.entries(value).map(([label, phrases]) => ({ label, phrases }));
  const commit = (next: readonly Row[]) => {
    const problem = problemWith(next, field);
    setError(problem ?? undefined);
    if (problem !== null) { setDraft(next); return; }
    setDraft(null);
    onChange(toRecord(next));
  };
  const set = (i: number, row: Row) => rows.map((r, j) => (j === i ? row : r));
  return (
    <>
      {rows.map((row, i) => (
        <div key={i} role="group" aria-label={m.optionLabel(i + 1)} className="flows-option">
          <div className="flows-option-head">
            <Input
              aria-label={m.optionLabel(i + 1)}
              disabled={disabled}
              autoFocus={added && i === rows.length - 1}
              value={row.label}
              onChange={(event) => { setDraft(set(i, { ...row, label: event.target.value })); setError(undefined); }}
              onBlur={() => { if (draft !== null) commit(draft); }}
            />
            {!disabled && <IconButton icon="trash" label={m.removeOption(row.label || String(i + 1))} onClick={() => { commit(rows.filter((_, j) => j !== i)); }} />}
          </div>
          <ChipsField label={m.optionPhrasesLabel(row.label || String(i + 1))} value={row.phrases} disabled={disabled} onChange={(phrases) => { commit(set(i, { ...row, phrases })); }} />
        </div>
      ))}
      {!disabled && <Button size="sm" icon="plus" onClick={() => { setAdded(true); setDraft([...rows, { label: '', phrases: [] }]); }}>{m.addOption}</Button>}
      <span className="hint">{m.optionPhrasesHint}</span>
      {error !== undefined && <span className="err" role="alert">{error}</span>}
    </>
  );
}
