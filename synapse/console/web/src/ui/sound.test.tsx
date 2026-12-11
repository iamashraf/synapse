import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { beep, SOUND_KEYS, unlockSound, useLocalFlag, useNewIdBeep } from './sound';

const started = vi.fn();
let state = 'running';
let resumeTo = 'running';
class FakeAudio {
  currentTime = 0; destination = {};
  get state() { return state; }
  resume = vi.fn(() => new Promise<void>((done) => { setTimeout(() => { state = resumeTo; done(); }, 0); }));
  createGain() { return { gain: { setValueAtTime: vi.fn(), exponentialRampToValueAtTime: vi.fn() }, connect: (n: unknown) => n }; }
  createOscillator() { const o = { frequency: { value: 0 }, connect: (n: unknown) => n, start: started, stop: vi.fn() }; return o; }
}

beforeEach(() => { state = 'running'; resumeTo = 'running'; started.mockClear(); vi.stubGlobal('AudioContext', FakeAudio); });
afterEach(() => { vi.unstubAllGlobals(); window.localStorage.clear(); });

describe('sound', () => {
  it('beeps when audio runs and reports false when the browser blocks it', () => {
    expect(beep()).toBe(true);
    expect(started).toHaveBeenCalledOnce();
    state = 'suspended';
    expect(beep()).toBe(false);
  });

  it('keeps a flag in local storage', () => {
    const { result, unmount } = renderHook(() => useLocalFlag(SOUND_KEYS.desk, true));
    expect(result.current[0]).toBe(true);
    act(() => { result.current[1](false); });
    unmount();
    expect(renderHook(() => useLocalFlag(SOUND_KEYS.desk, true)).result.current[0]).toBe(false);
  });

  it('stays silent on the first list, beeps for a new id, not for the same ones, and not when off', () => {
    const { rerender, result } = renderHook(({ ids, on }) => useNewIdBeep(ids, on), { initialProps: { ids: ['a'] as string[] | undefined, on: true } });
    expect(started).not.toHaveBeenCalled();
    rerender({ ids: ['a'], on: true });
    rerender({ ids: ['a', 'b'], on: true });
    expect(started).toHaveBeenCalledOnce();
    rerender({ ids: ['a', 'b', 'c'], on: false });
    expect(started).toHaveBeenCalledOnce();
    state = 'suspended';
    rerender({ ids: ['a', 'b', 'c', 'd'], on: true });
    expect(result.current.blocked).toBe(true);
  });

  it('reports the state after the resume has finished, not before', async () => {
    state = 'suspended';
    await expect(unlockSound()).resolves.toBe(true);
    state = 'suspended'; resumeTo = 'suspended';
    await expect(unlockSound()).resolves.toBe(false);
  });

  it('enable clears blocked only once the browser lets audio run', async () => {
    const { rerender, result } = renderHook(({ ids }) => useNewIdBeep(ids, true), { initialProps: { ids: ['a'] } });
    state = 'suspended'; resumeTo = 'suspended';
    rerender({ ids: ['a', 'b'] });
    expect(result.current.blocked).toBe(true);
    await act(async () => { result.current.enable(); await new Promise((r) => setTimeout(r, 5)); });
    expect(result.current.blocked).toBe(true);
    resumeTo = 'running';
    await act(async () => { result.current.enable(); await new Promise((r) => setTimeout(r, 5)); });
    expect(result.current.blocked).toBe(false);
  });

  it('with `first`, ids already present on the first read count as new', () => {
    renderHook(() => useNewIdBeep(['a'], true, { first: true }));
    expect(started).toHaveBeenCalledOnce();
  });
});
