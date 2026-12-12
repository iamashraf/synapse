import { useEffect, useId, useRef, useState } from 'react';
import type { StepField } from '@/api';
import { Button, IconButton, Input } from '@/ui';
import { messages } from '../messages';
import { checkOptions, hasDuplicate, PHRASES } from './fields';
import { ChipsField } from './ChipsField';

const m = messages.editor.inspector;

interface Row { readonly id: string; readonly label: string; readonly phrases: readonly string[] }

let seq = 0;
const mint = () => `row${String(seq++)}`;
const fromValue = (value: Readonly<Record<string, readonly string[]>>): readonly Row[] => Object.entries(value).map(([label, phrases]) => ({ id: mint(), label, phrases }));
const toRecord = (rows: readonly Row[]): Record<string, string[]> => Object.fromEntries(rows.map((r) => [r.label.trim(), [...r.phrases]]));

function problemWith(rows: readonly Row[], field: StepField): string | null {
  if (rows.some((r) => r.label.trim() === '')) return m.optionNoLabel;
  if (hasDuplicate(rows.map((r) => r.label))) return m.optionDuplicate;
  return checkOptions(toRecord(rows), field);
}

/** An invalid draft left behind when another step is selected, kept until the user comes back (or it becomes valid). The baseline says which saved value it was written against. */
const kept = new Map<string, { readonly baseline: string; readonly rows: readonly Row[] }>();
/** Fields on screen with an unsaved draft, and drafts the user chose to discard (so unmounting does not keep them). */
const live = new Set<string>();
const dropped = new Set<string>();
const ownedBy = (key: string, step: string) => key.startsWith(`${step}:`);

/** A new flow editor starts with no drafts: they belong to the editor that made them, and a step id repeats across flows. */
export function clearOptionDrafts(): void {
  kept.clear();
  dropped.clear();
}

/** Does this step have an options draft that is not saved? Asked before another step is selected. */
export const hasUnsavedOptions = (step: string): boolean => [...kept.keys(), ...live].some((key) => ownedBy(key, step));

/** The user agreed to lose the draft. */
export function discardUnsavedOptions(step: string): void {
  for (const key of [...kept.keys()]) if (ownedBy(key, step)) kept.delete(key);
  for (const key of live) if (ownedBy(key, step)) dropped.add(key);
}

interface Props {
  /** Names the field for the kept draft: the step id and the field. */
  readonly draftKey: string;
  readonly value: Readonly<Record<string, readonly string[]>>;
  readonly field: StepField;
  readonly disabled: boolean;
  /** Id of the text that says why the field is read only. */
  readonly reasonId?: string | undefined;
  readonly onChange: (next: Record<string, string[]>) => void;
}

/** Options as rows: a label and the phrases that pick it. Edits stay a draft until the whole set is valid, then it is written. */
export function OptionsField({ draftKey, value, field, disabled, reasonId, onChange }: Props) {
  const id = useId();
  const draft = kept.get(draftKey);
  const resumed = draft?.baseline === JSON.stringify(value);
  const [rows, setRows] = useState<readonly Row[]>(() => (resumed ? draft.rows : fromValue(value)));
  const [seen, setSeen] = useState(JSON.stringify(value));
  const [dirty, setDirty] = useState(resumed);
  const [error, setError] = useState<string | undefined>(() => (resumed ? problemWith(draft.rows, field) ?? undefined : undefined));
  const latest = useRef({ rows, dirty, baseline: JSON.stringify(value) });
  useEffect(() => { latest.current = { rows, dirty, baseline: seen }; });
  useEffect(() => { if (dirty) live.add(draftKey); else live.delete(draftKey); }, [dirty, draftKey]);
  useEffect(() => {
    kept.delete(draftKey);
    return () => {
      const l = latest.current;
      live.delete(draftKey);
      if (l.dirty && !dropped.has(draftKey)) kept.set(draftKey, { baseline: l.baseline, rows: l.rows });
      dropped.delete(draftKey);
    };
  }, [draftKey]);
  const focusRow = useRef<string | null>(null);
  const inputs = useRef(new Map<string, HTMLInputElement>());
  // A change that did not come from here (an undo) replaces the rows.
  if (JSON.stringify(value) !== seen) { setSeen(JSON.stringify(value)); setRows(fromValue(value)); setDirty(false); setError(undefined); }
  useEffect(() => {
    if (focusRow.current !== null) inputs.current.get(focusRow.current)?.focus();
    focusRow.current = null;
  });

  const commit = (next: readonly Row[]) => {
    if (disabled) return;
    setRows(next);
    const problem = problemWith(next, field);
    setError(problem ?? undefined);
    setDirty(problem !== null);
    if (problem !== null) return;
    const record = toRecord(next);
    setSeen(JSON.stringify(record));
    onChange(record);
  };
  const set = (i: number, row: Row) => rows.map((r, j) => (j === i ? row : r));
  const errorId = `${id}-error`;
  const describedBy = [error !== undefined ? errorId : undefined, disabled ? reasonId : undefined].filter(Boolean).join(' ') || undefined;
  return (
    <>
      {rows.map((row, i) => {
        const labelBad = (error === m.optionNoLabel && row.label.trim() === '') || (error === m.optionDuplicate && hasDuplicate([row.label, ...rows.filter((r) => r !== row).map((r) => r.label)]));
        const phrasesBad = error === m.optionPhrases(PHRASES.min, PHRASES.max) && (row.phrases.length < PHRASES.min || row.phrases.length > PHRASES.max);
        return (
          <div key={row.id} role="group" aria-label={m.optionLabel(i + 1)} className="flows-option">
            <div className="flows-option-head">
              <Input
                aria-label={m.optionLabel(i + 1)}
                ref={(el) => { if (el === null) inputs.current.delete(row.id); else inputs.current.set(row.id, el); }}
                readOnly={disabled}
                aria-disabled={disabled || undefined}
                aria-describedby={describedBy}
                aria-invalid={labelBad || undefined}
                value={row.label}
                onChange={(event) => { if (disabled) return; setRows(set(i, { ...row, label: event.target.value })); setDirty(true); setError(undefined); }}
                onBlur={() => { if (dirty) commit(rows); }}
              />
              {!disabled && <IconButton icon="trash" label={m.removeOption(row.label || String(i + 1))} onClick={() => { commit(rows.filter((_, j) => j !== i)); }} />}
            </div>
            <ChipsField label={m.optionPhrasesLabel(row.label || String(i + 1))} value={row.phrases} disabled={disabled} describedBy={describedBy} invalid={phrasesBad} onChange={(phrases) => { commit(set(i, { ...row, phrases })); }} />
          </div>
        );
      })}
      {!disabled && <Button size="sm" icon="plus" onClick={() => { const row = { id: mint(), label: '', phrases: [] }; focusRow.current = row.id; setRows([...rows, row]); setDirty(true); }}>{m.addOption}</Button>}
      <span className="hint">{dirty ? m.optionsUnsaved : m.optionPhrasesHint}</span>
      {error !== undefined && <span className="err" id={errorId} role="alert">{error}</span>}
    </>
  );
}
