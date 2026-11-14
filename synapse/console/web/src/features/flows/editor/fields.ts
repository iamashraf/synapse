/** Pure rules for the step inspector: which control a catalogue field gets, and how a value is checked. */
import type { JsonValue, StepField } from '@/api';
import { messages } from '../messages';

export type Control = 'text' | 'number' | 'bool' | 'select' | 'line' | 'tool' | 'agent' | 'json';

const m = messages.editor.inspector;

/** Real gateway kinds are string, int, bool, enum, list, map; the fixtures also use text, number and choice. */
export function controlFor(field: StepField): Control {
  if (field.options !== undefined) return 'select';
  switch (field.kind) {
    case 'bool': return 'bool';
    case 'int': case 'number': return 'number';
    case 'string': case 'text':
      if (field.name === 'tool') return 'tool';
      if (field.name === 'agent') return 'agent';
      return field.name === 'line' || field.name.endsWith('_line') ? 'line' : 'text';
    default: return 'json';
  }
}

/** The message for a raw text value that breaks the field's rules, else null. */
export function check(field: StepField, raw: string): string | null {
  const control = controlFor(field);
  if (raw.trim() === '') return field.required ? m.required : null;
  if (control === 'number') {
    const n = Number(raw);
    if (!Number.isInteger(n)) return m.number;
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
