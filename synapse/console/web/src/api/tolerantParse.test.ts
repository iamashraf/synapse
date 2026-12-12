import { describe, expect, it } from 'vitest';
import { callExplainEndpoint } from '@/features/wall/explainQueries';
import { parseChatMessages, parseProposals } from './assistantSchemas';
import { parseCatalogue } from './schemas';
import { literalOr } from './validate';

const tool = { name: 't', label: 'T', state_changing: false, kind: 'lookup', side_effect: 'read', state: 'active' };
const catalogue = { step_types: [], agents: [], lines: [], limits: {}, tools: [tool, { ...tool, name: 'n', kind: 'a_new_kind' }] };

describe('one odd value or row never blanks a page', () => {
  it('literalOr maps an unknown string to the fallback and still rejects a non-string', () => {
    const p = literalOr('unknown', 'a', 'b');
    expect([p('a'), p('zzz')]).toEqual(['a', 'unknown']);
    expect(() => p(3)).toThrow();
  });

  it('the catalogue keeps a tool of a kind it does not know', () => {
    expect(parseCatalogue(catalogue).tools.map((t) => t.kind)).toEqual(['lookup', 'unknown']);
  });

  it('builder chat and proposals drop only the bad row', () => {
    const msg = { id: 1, role: 'admin', text: 'hi' };
    expect(parseChatMessages({ items: [msg, { ...msg, id: 2, role: 'robot' }, { ...msg, id: 3 }], next: null }).items.map((m) => m.id)).toEqual([1, 3]);
    expect(parseChatMessages({ items: [msg, { ...msg, id: 2, role: 'robot' }], next: null }).dropped).toBe(1);
    const proposal = { id: 'p', kind: 'flow', name: 'f', base_rev: null, diff: { changes: [] }, risk: 'low', risk_raising: false, status: 'staged', issues: [] };
    expect(parseProposals({ items: [proposal, { ...proposal, id: 'q', status: 'weird' }] }).items.map((p) => p.id)).toEqual(['p']);
    expect(parseProposals({ items: [proposal, { ...proposal, id: 'q', status: 'weird' }] }).dropped).toBe(1);
  });

  it('the call story keeps its turns when one turn is malformed', () => {
    const base = { call_id: 'c', turns: [{ seq: 'bad' }, { seq: 1, at: null, prompt: null, steps: [], decisions: [{ action: 5 }], worker: [], grounding: null, timing: null }], decisions: 'ok', worker: 'ok', memory: null, cost: null };
    const out = callExplainEndpoint.parse(base);
    expect(out.turns).toHaveLength(1);
    expect(out.dropped).toBe(2); // the bad turn and the bad decision inside the kept one, so the page can say so
    expect(out.turns[0]?.decisions).toHaveLength(0);
  });
});
