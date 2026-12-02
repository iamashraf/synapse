import { act, renderHook } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { useVoiceAutoSave } from './useVoiceAutoSave';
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
