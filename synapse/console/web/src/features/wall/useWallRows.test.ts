import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { CallSummary } from '@/api';
import { useWallRows } from './useWallRows';

const call = (id: string) => ({ id, line: 'main' }) as CallSummary;

describe('useWallRows', () => {
  it('drops a held call the list no longer has', () => {
    const { result, rerender } = renderHook(({ items }) => useWallRows(items, () => true), { initialProps: { items: [call('a')] } });
    rerender({ items: [call('a'), call('b')] });
    expect(result.current.heldCount).toBe(1);
    rerender({ items: [call('a')] });
    expect(result.current.heldCount).toBe(0);
  });

  it('release shows the held calls and leaves nothing held', () => {
    const { result, rerender } = renderHook(({ items }) => useWallRows(items, () => true), { initialProps: { items: [call('a')] } });
    rerender({ items: [call('a'), call('b')] });
    act(() => { result.current.release(); });
    expect(result.current.heldCount).toBe(0);
    expect(result.current.rows?.map((c) => c.id)).toEqual(['a', 'b']);
  });
});
