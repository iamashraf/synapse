/** Pure rules for the step inspector: which control a catalogue field gets, and how a value is checked. */
import type { JsonValue, StepField } from '@/api';
import { messages } from '../messages';

export type Control = 'text' | 'number' | 'bool' | 'select' | 'line' | 'tool' | 'agent' | 'tools' | 'options' | 'chips' | 'hidden' | 'json';

/** How many phrases one option may hold. */
export const PHRASES = { min: 1, max: 6 } as const;

const m = messages.editor.inspector;

/** The value as a list of strings; null when it is anything else. Absent counts as empty. */
export function asStrings(value: JsonValue | undefined): readonly string[] | null {
  if (value === undefined) return [];
  return Array.isArray(value) && value.every((v): v is string => typeof v === 'string') ? value : null;
}

/** The value as options (label to phrases); null when it is anything else. Absent counts as none. */
export function asOptions(value: JsonValue | undefined): Readonly<Record<string, readonly string[]>> | null {
  if (value === undefined) return {};
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null;
  const out: Record<string, readonly string[]> = {};
  for (const [label, phrases] of Object.entries(value)) {
    const list = asStrings(phrases);
    if (list === null) return null;
    out[label] = list;
  }
  return out;
}

/** Real gateway kinds are string, int, bool, enum, list, map; the fixtures also use text, number and choice. */
export function controlFor(field: StepField, value?: JsonValue): Control {
  if (field.options !== undefined) return 'select';
  switch (field.kind) {
    case 'bool': return 'bool';
    case 'int': case 'number': return 'number';
    case 'string': case 'text':
      if (field.name === 'tool') return 'tool';
      if (field.name === 'agent') return 'agent';
      return field.name === 'line' || field.name.endsWith('_line') ? 'line' : 'text';
    case 'list':
      if (value !== undefined && asStrings(value) === null) return 'json';
      return field.name === 'tools' ? 'tools' : 'chips';
    case 'map':
      if (field.name === 'lines') return 'hidden';
      return field.name === 'options' && asOptions(value) !== null ? 'options' : 'json';
    default: return 'json';
  }
}

const same = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();

/** True when two labels differ only by case or edge spaces. */
export function hasDuplicate(labels: readonly string[]): boolean {
  return labels.some((l, i) => labels.findIndex((o) => same(o, l)) !== i);
}

/** The message for a set of options (label to phrases) that breaks the field's rules, else null. */
export function checkOptions(value: Readonly<Record<string, readonly string[]>>, field: StepField): string | null {
  const entries = Object.entries(value);
  if (field.min !== undefined && entries.length < field.min) return m.optionsMin(field.min);
  if (field.max !== undefined && entries.length > field.max) return m.optionsMax(field.max);
  if (entries.some(([, phrases]) => phrases.length < PHRASES.min || phrases.length > PHRASES.max)) return m.optionPhrases(PHRASES.min, PHRASES.max);
  if (hasDuplicate(entries.map(([label]) => label))) return m.optionDuplicate;
  // The server's rules (synapse/flow/model.py): the same checks here, so the error shows before the save.
  if (entries.some(([label]) => !/^[a-z][a-z0-9_]{0,31}$/.test(label))) return m.optionLabelShape;
  if (entries.some(([, phrases]) => phrases.some((p) => !/^[a-z][a-z' ]{0,39}$/.test(p)))) return m.optionPhraseShape;
  return null;
}

/** The message for a raw text value that breaks the field's rules, else null. */
export function check(field: StepField, raw: string): string | null {
  const control = controlFor(field);
  if (raw.trim() === '') return field.required ? m.required : null;
  if (control === 'number') {
    const n = Number(raw);
    if (!/^-?\d+$/.test(raw.trim())) return m.number;
    if (field.min !== undefined && n < field.min) return m.min(field.min);
    return field.max !== undefined && n > field.max ? m.max(field.max) : null;
  }
  return control === 'text' && field.max !== undefined && raw.length > field.max ? m.maxLength(field.max) : null;
}

/** What to write to the graph for a raw value that passed `check`; null clears an optional field. */
export function toValue(field: StepField, raw: string): JsonValue {
  if (raw.trim() === '') return null;
  return controlFor(field) === 'number' ? Number(raw) : raw;
}

export function hintFor(field: StepField): string | undefined {
  return controlFor(field) === 'number' ? m.range(field.min, field.max) || undefined : undefined;
}
