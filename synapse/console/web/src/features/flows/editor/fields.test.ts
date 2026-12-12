import { describe, expect, it } from 'vitest';
import type { StepField } from '@/api';
import { check, checkOptions, controlFor } from './fields';

const f = (name: string, kind: string, extra: Partial<StepField> = {}): StepField => ({ name, kind, required: false, ...extra });

describe('controlFor', () => {
  it('picks the typed editors for lists and maps', () => {
    expect(controlFor(f('tools', 'list'))).toBe('tools');
    expect(controlFor(f('options', 'map'))).toBe('options');
    expect(controlFor(f('lines', 'map'))).toBe('hidden');
    expect(controlFor(f('tags', 'list'))).toBe('chips');
    expect(controlFor(f('tags', 'list'), ['a', 'b'])).toBe('chips');
    expect(controlFor(f('tags', 'list'), [{ a: 1 }])).toBe('json');
    expect(controlFor(f('other', 'map'))).toBe('json');
  });
});

describe('check', () => {
  it('takes whole decimal numbers only', () => {
    const n = f('limit', 'int');
    for (const raw of ['0x10', '1e2', '1.0', '+', '--1']) expect(check(n, raw), raw).not.toBeNull();
    for (const raw of ['5', ' 12 ', '-3']) expect(check(n, raw), raw).toBeNull();
  });
});

describe('checkOptions', () => {
  const field = f('options', 'map', { min: 2, max: 6 });
  const ok = { a: ['x'], b: ['y'] };
  it('refuses a label or phrase the server would refuse', () => {
    expect(checkOptions({ 'Yes!': ['yes'], no: ['no'] }, field)).toContain('label starts');
    expect(checkOptions({ yes: ['Yes'], no: ['no'] }, field)).toContain('phrase starts');
    expect(checkOptions({ yes: ['yes, please'], no: ['no'] }, field)).toContain('phrase starts');
  });
  it('accepts a valid set', () => { expect(checkOptions(ok, field)).toBeNull(); });
  it('counts options', () => {
    expect(checkOptions({ a: ['x'] }, field)).toBe('Add at least 2 options.');
    expect(checkOptions(Object.fromEntries('abcdefg'.split('').map((k) => [k, ['x']])), field)).toBe('At most 6 options.');
  });
  it('needs 1 to 6 phrases per option', () => {
    expect(checkOptions({ a: ['x'], b: [] }, field)).toBe('Each option needs 1 to 6 phrases.');
    expect(checkOptions({ a: ['x'], b: ['1', '2', '3', '4', '5', '6', '7'] }, field)).toBe('Each option needs 1 to 6 phrases.');
  });
  it('refuses two labels that differ only by case or spaces', () => {
    expect(checkOptions({ Card: ['x'], ' card': ['y'] }, field)).toBe('Two options have the same label.');
  });
});
