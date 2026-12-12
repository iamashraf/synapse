import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ApiError, type Proposal } from '@/api';
import { dropsTyped, useVoiceAutoSave } from './useVoiceAutoSave';
import type { useMessages, useProposals } from './queries';

const save = vi.hoisted(() => vi.fn(() => Promise.resolve({})));
vi.mock('./queries', () => ({ isDown: () => false, isUnconfigured: () => false, useAutoSave: () => ({ isPending: false, mutateAsync: save }) }));

const prop = (id: string, kind: string, name: string) => ({ id, kind, name, status: 'staged', issues: [], baseRev: 1, diff: { changes: [] } });
const list = (items: unknown[]) => ({ data: { items }, isError: false, isFetching: false, dataUpdatedAt: 2, refetch: vi.fn() }) as unknown as ReturnType<typeof useProposals>;
const thread = { dataUpdatedAt: 1 } as unknown as ReturnType<typeof useMessages>;

it('saves only the proposals the filter accepts', () => {
  const only = (p: { kind: string; name: string }) => p.kind === 'flow' && p.name === 'a';
  const { result, rerender } = renderHook(({ p }) => useVoiceAutoSave('s', p, only, thread, vi.fn()), { initialProps: { p: list([]) } });
  act(() => { result.current.onVoice(true); });
  rerender({ p: list([prop('p1', 'flow', 'a'), prop('p2', 'flow', 'b'), prop('p3', 'tool', 'a')]) });
  expect(save).toHaveBeenCalledTimes(1);
  expect(save).toHaveBeenCalledWith(expect.objectContaining({ id: 'p1' }));
});

// the banner says why a save failed and what to do next, as the card does for the same accept errors
it.each([
  [412, 'conflict', /for a automatically\. The draft changed after this was proposed\. Ask the assistant to propose it again\./],
  [409, 'conflict', /for a automatically\. It is no longer open\. Ask the assistant to propose it again\./],
  [400, 'bad_request', /for a automatically\. It no longer passes the draft check\. Ask the assistant to fix it\./],
  [500, 'internal', /for a automatically\. Use Save as draft on its card to try again\./],
])('names the cause of a failed save (%i)', async (status, code, text) => {
  save.mockRejectedValueOnce(new ApiError('http', 'x', status, code));
  const { result, rerender } = renderHook(({ p }) => useVoiceAutoSave('s', p, undefined, thread, vi.fn()), { initialProps: { p: list([]) } });
  act(() => { result.current.onVoice(true); });
  await act(async () => { rerender({ p: list([prop(`q${String(status)}`, 'flow', 'a')]) }); await Promise.resolve(); });
  expect(result.current.saveFailed).toMatch(text);
});

const with1 = (path: string, op: 'add' | 'remove' | 'replace', before: unknown = null, kind = 'flow'): Proposal =>
  ({ id: 'p', kind, name: 'f', baseRev: 1, risk: 'R0', riskRaising: false, status: 'staged', issues: [], diff: { changes: [{ id: 'c0', path, op, before, after: null }] } }) as Proposal;

describe('dropsTyped', () => {
  it('holds a removal or rewrite of schema, state, set, when or a call step', () => {
    for (const p of [with1('schema', 'replace', 2), with1('state', 'remove'), with1('state.tries.default', 'replace', 0),
      with1('steps.a.set.no.asked_twice', 'remove'), with1('steps.a.when.timeout', 'replace'), with1('steps.go', 'remove', { type: 'call', flow: 'x' }),
      with1('steps.b', 'remove', { type: 'agent', when: {} })]) expect(dropsTyped(p)).toBe(true);
  });
  it('lets plain edits, additions and other kinds through', () => {
    for (const p of [with1('state', 'add'), with1('steps.a.max_turns', 'replace', 200), with1('steps.old', 'remove', { type: 'end' }),
      with1('state', 'remove', null, 'agent')]) expect(dropsTyped(p)).toBe(false);
  });
});
