import { describe, expect, it } from 'vitest';
import type { ChatMessages } from '@/api';
import { jobOf } from './ChatPanel';

const admin = { id: 1, role: 'admin', text: 'go' } as const;
const tool = (id: number, text: string, ok = true) => ({ id, role: 'tool', text, ok, code: null }) as const;
const said = { id: 9, role: 'assistant', text: 'done', code: null } as const;
const items = (...x: ChatMessages['items']) => x;

describe('jobOf', () => {
  it('works while only the admin has spoken', () => {
    expect(jobOf(items(admin))).toBe('working');
  });
  it('keeps working through reads and refused steps', () => {
    expect(jobOf(items(admin, tool(2, 'flows.read')))).toBe('working');
    expect(jobOf(items(admin, tool(2, 'draft.propose', false)))).toBe('working');
  });
  it('is not working once a proposal is staged: the turn can end with no words (a retry that finds it staged)', () => {
    expect(jobOf(items(admin, tool(2, 'draft.propose')))).toBeNull();
  });
  it('a proposal from an earlier turn does not end the next one', () => {
    expect(jobOf(items(admin, tool(2, 'draft.propose'), said, { ...admin, id: 10 }))).toBe('working');
  });
  it('is done after an answer', () => {
    expect(jobOf(items(admin, tool(2, 'draft.propose'), said))).toBe('done');
  });
  it('fails when the last step was refused and the turn staged nothing', () => {
    expect(jobOf(items(admin, tool(2, 'draft.propose', false), said))).toBe('failed');
  });
  it('is done when a proposal was staged, even if a later step was refused (gate.request before the draft is saved)', () => {
    expect(jobOf(items(admin, tool(2, 'draft.propose'), tool(3, 'gate.request', false), said))).toBe('done');
  });
  it('a proposal from an earlier turn does not save a refused one from failing', () => {
    expect(jobOf(items(admin, tool(2, 'draft.propose'), said, { ...admin, id: 10 }, tool(11, 'gate.request', false), { ...said, id: 12 }))).toBe('failed');
  });
});
