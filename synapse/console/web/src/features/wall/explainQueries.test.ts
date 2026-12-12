import { describe, expect, it } from 'vitest';
import { callExplainEndpoint } from './explainQueries';

describe('one odd value or row never blanks a page', () => {
  it('the call story keeps its turns when one turn is malformed', () => {
    const base = { call_id: 'c', turns: [{ seq: 'bad' }, { seq: 1, at: null, prompt: null, steps: [], decisions: [{ action: 5 }], worker: [], grounding: null, timing: null }], decisions: 'ok', worker: 'ok', memory: null, cost: null };
    const out = callExplainEndpoint.parse(base);
    expect(out.turns).toHaveLength(1);
    expect(out.dropped).toBe(2); // the bad turn and the bad decision inside the kept one, so the page can say so
    expect(out.turns[0]?.decisions).toHaveLength(0);
  });
});
