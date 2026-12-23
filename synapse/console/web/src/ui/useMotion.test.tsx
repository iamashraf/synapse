import { act, fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import css from './motion.css?raw';
import { tiltFor, useMagnetic, useTilt } from './useMotion';

/** matchMedia where only the listed queries match. */
function media(matching: readonly string[]) {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: matching.some((m) => query.includes(m)), media: query, addEventListener: () => undefined, removeEventListener: () => undefined }));
}
/** requestAnimationFrame that runs only when the test says so. */
let frames: FrameRequestCallback[] = [];
const flush = () => { const run = frames; frames = []; act(() => { run.forEach((f) => { f(0); }); }); };
beforeEach(() => {
  frames = [];
  vi.stubGlobal('requestAnimationFrame', (f: FrameRequestCallback) => frames.push(f));
  vi.stubGlobal('cancelAnimationFrame', () => undefined);
});
afterEach(() => { vi.unstubAllGlobals(); });

const Magnet = (props: { readonly disabled?: boolean }) => <button ref={useMagnetic()} {...(props.disabled === true ? { 'aria-disabled': true } : {})}>Create</button>;
const Card = () => <div ref={useTilt()} data-testid="card">tile</div>;
const rect = (el: HTMLElement) => {
  const get = vi.fn(() => ({ left: 0, top: 0, width: 100, height: 40, right: 100, bottom: 40, x: 0, y: 0, toJSON: () => ({}) }));
  el.getBoundingClientRect = get;
  return get;
};
/** The declarations of the first rule whose selector matches exactly. */
const rule = (selector: string) => { const i = css.indexOf(`${selector} {`); return i < 0 ? '' : css.slice(css.indexOf('{', i), css.indexOf('}', i)); };

describe('tiltFor', () => {
  it('follows speed, caps it small and ignores a zero interval', () => {
    expect(tiltFor(1, 10)).toBeCloseTo(0.2);
    expect(tiltFor(-500, 10)).toBe(-1.5);
    expect(tiltFor(500, 10)).toBe(1.5);
    expect(tiltFor(5, 0)).toBe(0);
  });
});

describe('useMagnetic', () => {
  it('is at rest until the pointer enters, reads the rect once, and moves only on a frame', () => {
    media([]);
    const { getByRole } = render(<Magnet />);
    const b = getByRole('button');
    const get = rect(b);
    expect(b.hasAttribute('data-near')).toBe(false);
    fireEvent.pointerEnter(b);
    expect(b.hasAttribute('data-near')).toBe(true);
    fireEvent.pointerMove(b, { clientX: 100, clientY: 20 });
    fireEvent.pointerMove(b, { clientX: 100, clientY: 20 });
    fireEvent.pointerMove(b, { clientX: 100, clientY: 20 });
    expect(b.style.getPropertyValue('--mx')).toBe('');
    expect(frames).toHaveLength(1);
    flush();
    expect(b.style.getPropertyValue('--mx')).toBe('0.5');
    expect(get).toHaveBeenCalledTimes(1);
    fireEvent.pointerLeave(b);
    expect(b.hasAttribute('data-near')).toBe(false);
    expect(b.style.getPropertyValue('--mx')).toBe('');
  });

  it('does not pull a disabled or busy button', () => {
    media([]);
    const { getByRole } = render(<Magnet disabled />);
    fireEvent.pointerEnter(getByRole('button'));
    expect(getByRole('button').hasAttribute('data-near')).toBe(false);
  });

  it.each([['reduced motion', '(prefers-reduced-motion'], ['touch', '(pointer: coarse']])('does nothing for %s', (_n, query) => {
    media([query]);
    const { getByRole } = render(<Magnet />);
    fireEvent.pointerEnter(getByRole('button'));
    expect(getByRole('button').classList.contains('magnetic')).toBe(false);
    expect(getByRole('button').hasAttribute('data-near')).toBe(false);
  });

  it('follows a remounted node', () => {
    media([]);
    const { rerender, getByRole } = render(<Magnet key="a" />);
    rerender(<Magnet key="b" />);
    fireEvent.pointerEnter(getByRole('button'));
    expect(getByRole('button').hasAttribute('data-near')).toBe(true);
  });
});

describe('useTilt', () => {
  it('tilts only while the pointer is over, a hair at most, and is off for touch and reduced motion', () => {
    media([]);
    const on = render(<Card />);
    const card = on.getByTestId('card');
    expect(card.hasAttribute('data-near')).toBe(false);
    fireEvent.pointerEnter(card);
    expect(card.hasAttribute('data-near')).toBe(true);
    fireEvent.pointerMove(card, { clientX: 0 });
    fireEvent.pointerMove(card, { clientX: 400 });
    expect(Math.abs(Number(card.style.getPropertyValue('--tilt')))).toBeLessThanOrEqual(1.5);
    fireEvent.pointerLeave(card);
    expect(card.hasAttribute('data-near')).toBe(false);
    expect(card.style.getPropertyValue('--tilt')).toBe('');
    on.unmount();
    media(['(pointer: coarse']);
    const off = render(<Card />);
    fireEvent.pointerEnter(off.getByTestId('card'));
    expect(off.getByTestId('card').hasAttribute('data-near')).toBe(false);
  });
});

describe('motion.css', () => {
  it('keeps no transform, perspective or will-change at rest', () => {
    for (const sel of ['.tilt', '.magnetic']) {
      const at = rule(sel);
      expect(at).not.toBe('');
      expect(at).not.toMatch(/perspective|will-change|(^|[;\s])(transform|translate):/);
    }
    expect(rule('.tilt[data-near]')).toMatch(/perspective/);
    expect(rule('.magnetic[data-near]')).toMatch(/translate:/);
  });
  it('pulls and tilts a hair', () => {
    expect(Number(/--pull:\s*([\d.]+)/.exec(css)?.[1])).toBeLessThanOrEqual(0.2);
    expect(Number(/--tilt-max:\s*([\d.]+)/.exec(css)?.[1])).toBeLessThanOrEqual(1.5);
  });
  it('has no reduced-motion block of its own: base.css already stops every animation', () => {
    expect(css).not.toMatch(/@media \(prefers-reduced-motion/);
  });
});
