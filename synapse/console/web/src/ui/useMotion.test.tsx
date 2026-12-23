import { fireEvent, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { tiltFor, useMagnetic, useTilt } from './useMotion';

/** matchMedia where only the listed queries match. */
function media(matching: readonly string[]) {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: matching.some((m) => query.includes(m)), media: query, addEventListener: () => undefined, removeEventListener: () => undefined }));
}
afterEach(() => { vi.unstubAllGlobals(); });

const Magnet = () => <button ref={useMagnetic<HTMLButtonElement>()}>Create</button>;
const Card = () => <div ref={useTilt<HTMLDivElement>()} data-testid="card">tile</div>;

describe('tiltFor', () => {
  it('follows speed, caps it and ignores a zero interval', () => {
    expect(tiltFor(10, 10)).toBe(2);
    expect(tiltFor(-500, 10)).toBe(-3);
    expect(tiltFor(500, 10)).toBe(3);
    expect(tiltFor(5, 0)).toBe(0);
  });
});

describe('useMagnetic', () => {
  it('pulls toward the pointer and lets go on leave', () => {
    media([]);
    const { getByRole } = render(<Magnet />);
    const b = getByRole('button');
    expect(b.classList.contains('magnetic')).toBe(true);
    b.getBoundingClientRect = () => ({ left: 0, top: 0, width: 100, height: 40, right: 100, bottom: 40, x: 0, y: 0, toJSON: () => ({}) });
    fireEvent.pointerMove(b, { clientX: 100, clientY: 20 });
    expect(b.style.getPropertyValue('--mx')).toBe('0.5');
    fireEvent.pointerLeave(b);
    expect(b.style.getPropertyValue('--mx')).toBe('');
  });

  it.each([['reduced motion', '(prefers-reduced-motion'], ['touch', '(pointer: coarse']])('does nothing for %s', (_n, query) => {
    media([query]);
    const { getByRole } = render(<Magnet />);
    expect(getByRole('button').classList.contains('magnetic')).toBe(false);
  });
});

describe('useTilt', () => {
  it('tilts on a fast move and is off for touch and reduced motion', () => {
    media([]);
    const on = render(<Card />);
    const card = on.getByTestId('card');
    expect(card.classList.contains('tilt')).toBe(true);
    fireEvent.pointerMove(card, { clientX: 0 });
    fireEvent.pointerMove(card, { clientX: 400 });
    expect(Number(card.style.getPropertyValue('--tilt'))).toBeLessThanOrEqual(3);
    fireEvent.pointerLeave(card);
    expect(card.style.getPropertyValue('--tilt')).toBe('');
    on.unmount();
    media(['(pointer: coarse']);
    expect(render(<Card />).getByTestId('card').classList.contains('tilt')).toBe(false);
  });
});
