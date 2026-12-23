import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Composer } from '../../features/chat/Composer';
import { Log } from '../../features/chat/Log';
import { initial } from '../../state/machine';
import { HOLD_MS, HoldConfirm } from './HoldConfirm';
import { useFinePointer, useReducedMotion } from './media';
import { MAGNET_MAX_REM, TILT_MAX_DEG, useMagnet, useTilt } from './pointerFx';
import { ProgressButton } from './ProgressButton';
import css from './motion.css?raw';
import tokens from '../../styles/tokens.css?raw';

type Listener = () => void;
/** matchMedia that answers from a table and lets a test flip a query and tell the listeners. */
function media(table: Record<string, boolean>) {
  const listeners = new Map<string, Set<Listener>>();
  vi.stubGlobal('matchMedia', (q: string) => ({
    get matches() { return table[q] ?? false; },
    media: q,
    addEventListener: (_: string, l: Listener) => { (listeners.get(q) ?? listeners.set(q, new Set()).get(q))?.add(l); },
    removeEventListener: (_: string, l: Listener) => { listeners.get(q)?.delete(l); },
  }));
  return (q: string, on: boolean) => { table[q] = on; act(() => { listeners.get(q)?.forEach((l) => { l(); }); }); };
}
const REDUCED = '(prefers-reduced-motion: reduce)';
const FINE = '(pointer: fine)';
const COARSE = '(pointer: coarse)';
const mouse = { [FINE]: true };
const rect = (el: Element, r: { left: number; top: number; width: number; height: number }) => {
  el.getBoundingClientRect = () => ({ ...r, right: r.left + r.width, bottom: r.top + r.height, x: r.left, y: r.top, toJSON: () => r });
};

beforeEach(() => { vi.unstubAllGlobals(); vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { cb(0); return 0; }); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('media hooks', () => {
  it('follow the setting live', () => {
    const flip = media({});
    const { result } = renderHook(() => useReducedMotion());
    expect(result.current).toBe(false);
    flip(REDUCED, true);
    expect(result.current).toBe(true);
  });
  it('count only a mouse or pen as a fine pointer', () => {
    media({ [FINE]: true, [COARSE]: true });
    expect(renderHook(() => useFinePointer()).result.current).toBe(false);
    media(mouse);
    expect(renderHook(() => useFinePointer()).result.current).toBe(true);
  });
});

describe('button to progress', () => {
  const order = ['sending', 'delivered', 'answered'] as const;
  const stages = { sending: 'Sending', delivered: 'Sent' };
  it('keeps one stable name; the stage is a bar and one polite line, silent once answered', () => {
    const { rerender } = render(<ProgressButton phase="idle" order={order} label="Send" stages={stages} />);
    const button = screen.getByRole('button', { name: 'Send' });
    expect(button.querySelectorAll('.pbar i.on')).toHaveLength(0);
    expect(screen.getByRole('status')).toHaveTextContent('');
    rerender(<ProgressButton phase="sending" order={order} label="Send" stages={stages} />);
    expect(screen.getByRole('button', { name: 'Send' })).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByRole('status')).toHaveTextContent('Sending');
    rerender(<ProgressButton phase="answered" order={order} label="Send" stages={stages} />);
    const done = screen.getByRole('button', { name: 'Send' });
    expect(done.querySelectorAll('.pbar i.on')).toHaveLength(3);
    expect(done.hasAttribute('aria-busy')).toBe(false);
    expect(screen.getByRole('status')).toHaveTextContent('');
  });
});

describe('the composer send button', () => {
  it('keeps the name Send while it goes Sending, Sent, answered from real events, and back when the send fails', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    media(mouse);
    let finish: (ok: boolean) => void = () => undefined;
    const onSend = vi.fn(() => new Promise<boolean>((res) => { finish = res; }));
    const { rerender } = render(<Composer chips={false} replies={0} onSend={onSend} />);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const send = () => screen.getByRole('button', { name: 'Send' });
    await user.type(screen.getByLabelText('Message'), 'hello');
    await user.click(send());
    expect(send()).toHaveAttribute('data-phase', 'sending');
    expect(screen.getByRole('status')).toHaveTextContent('Sending');
    await act(async () => { finish(true); await Promise.resolve(); });
    expect(send()).toHaveAttribute('data-phase', 'delivered');
    expect(screen.getByRole('status')).toHaveTextContent('Sent');
    rerender(<Composer chips={false} replies={1} onSend={onSend} />);
    expect(send()).toHaveAttribute('data-phase', 'answered');
    expect(screen.getByRole('status')).toHaveTextContent('');
    act(() => { vi.advanceTimersByTime(4000); });
    expect(send()).toHaveAttribute('data-phase', 'idle');

    await user.type(screen.getByLabelText('Message'), 'again');
    await user.click(send());
    await act(async () => { finish(false); await Promise.resolve(); });
    expect(send()).toHaveAttribute('data-phase', 'idle');
    expect(screen.getByLabelText<HTMLInputElement>('Message').value).toBe('again');
  });
});

describe('hold to confirm', () => {
  const setup = () => {
    const onConfirm = vi.fn();
    render(<HoldConfirm onConfirm={onConfirm} hint="Hold for a second">Hold to end</HoldConfirm>);
    return { onConfirm, button: screen.getByRole('button', { name: 'Hold to end' }) };
  };
  it('confirms once after the full hold and not before', () => {
    vi.useFakeTimers();
    media(mouse);
    const { onConfirm, button } = setup();
    fireEvent.pointerDown(button, { button: 0 });
    expect(button.className).toContain('holding');
    act(() => { vi.advanceTimersByTime(HOLD_MS - 1); });
    expect(onConfirm).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(1); });
    expect(onConfirm).toHaveBeenCalledOnce();
    act(() => { vi.advanceTimersByTime(HOLD_MS * 3); });
    expect(onConfirm).toHaveBeenCalledOnce();
  });
  it('cancels on release, on leaving the button and on Escape', () => {
    vi.useFakeTimers();
    media(mouse);
    const { onConfirm, button } = setup();
    for (const cancel of [() => fireEvent.pointerUp(button), () => fireEvent.pointerLeave(button), () => fireEvent.keyDown(button, { key: 'Escape' })]) {
      fireEvent.pointerDown(button, { button: 0 });
      act(() => { vi.advanceTimersByTime(HOLD_MS / 2); });
      cancel();
      act(() => { vi.advanceTimersByTime(HOLD_MS); });
    }
    expect(onConfirm).not.toHaveBeenCalled();
    expect(button.className).not.toContain('holding');
  });
  it('can be held from the keyboard with Enter or Space, and a single key tap does not confirm', () => {
    vi.useFakeTimers();
    media(mouse);
    const { onConfirm, button } = setup();
    fireEvent.keyDown(button, { key: 'Enter' });
    fireEvent.keyUp(button, { key: 'Enter' });
    act(() => { vi.advanceTimersByTime(HOLD_MS); });
    expect(onConfirm).not.toHaveBeenCalled();
    fireEvent.keyDown(button, { key: ' ' });
    act(() => { vi.advanceTimersByTime(HOLD_MS); });
    expect(onConfirm).toHaveBeenCalledOnce();
  });
  it('is not drawn with reduced motion: End chat beside it is the one press', () => {
    media({ [REDUCED]: true });
    render(<HoldConfirm onConfirm={vi.fn()} hint="Hold for a second">Hold to end</HoldConfirm>);
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.queryByText('Hold for a second')).toBeNull();
  });
  it('names its hint for screen readers', () => {
    const { button } = setup();
    expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent('Hold for a second');
  });
});

function Magnet({ disabled = false }: { disabled?: boolean }) {
  const ref = useRef<HTMLButtonElement>(null);
  useMagnet(ref);
  return <button ref={ref} aria-disabled={disabled || undefined} type="button">Send</button>;
}
function Tilt() {
  const ref = useRef<HTMLLabelElement>(null);
  useTilt(ref);
  return <label ref={ref}>Card</label>;
}

describe('magnetic button', () => {
  const near = (button: HTMLElement) => {
    rect(button, { left: 200, top: 200, width: 100, height: 40 });
    fireEvent.pointerMove(window, { clientX: 330, clientY: 220 });
  };
  it('leans toward a nearby mouse by at most the cap, and resets when the pointer is far', () => {
    media(mouse);
    render(<Magnet />);
    const button = screen.getByRole('button');
    near(button);
    const x = parseFloat(button.style.getPropertyValue('--mx'));
    expect(x).toBeGreaterThan(0);
    expect(x).toBeLessThanOrEqual(MAGNET_MAX_REM);
    expect(button.hasAttribute('data-near')).toBe(true);
    fireEvent.pointerMove(window, { clientX: 900, clientY: 900 });
    expect(button.style.getPropertyValue('--mx')).toBe('');
    expect(button.hasAttribute('data-near')).toBe(false);
  });
  it.each([['reduced motion', { [FINE]: true, [REDUCED]: true }], ['touch', { [FINE]: true, [COARSE]: true }], ['no fine pointer', {}]])('does nothing with %s', (_n, table) => {
    media(table);
    render(<Magnet />);
    near(screen.getByRole('button'));
    expect(screen.getByRole('button').style.getPropertyValue('--mx')).toBe('');
  });
  it('does nothing while the button is disabled', () => {
    media(mouse);
    render(<Magnet disabled />);
    near(screen.getByRole('button'));
    expect(screen.getByRole('button').style.getPropertyValue('--mx')).toBe('');
  });
});

describe('velocity tilt', () => {
  const sweep = (card: HTMLElement) => {
    for (const [clientX, at] of [[0, 10], [400, 20]] as const) {
      const move = new MouseEvent('pointermove', { clientX, bubbles: true });
      Object.defineProperty(move, 'timeStamp', { value: at });
      act(() => { card.dispatchEvent(move); });
    }
  };
  it('tips with pointer speed, never past the cap, and resets on leave', () => {
    media(mouse);
    render(<Tilt />);
    const card = screen.getByText('Card');
    sweep(card);
    expect(card.style.getPropertyValue('--ry')).toBe(`${String(TILT_MAX_DEG)}deg`);
    expect(card.hasAttribute('data-near')).toBe(true);
    fireEvent.pointerLeave(card);
    expect(card.style.getPropertyValue('--ry')).toBe('');
    expect(card.hasAttribute('data-near')).toBe(false);
  });
  it.each([['reduced motion', { [FINE]: true, [REDUCED]: true }], ['touch', { [FINE]: true, [COARSE]: true }]])('does nothing with %s', (_n, table) => {
    media(table);
    render(<Tilt />);
    sweep(screen.getByText('Card'));
    expect(screen.getByText('Card').style.getPropertyValue('--ry')).toBe('');
  });
});

describe('skeleton handoff in the log', () => {
  const log = (extra: Partial<typeof initial>) => ({ ...initial, mode: 'chat' as const, ...extra });
  it('shows a bubble-shaped skeleton while the assistant types, hidden from screen readers, with a spoken line', () => {
    render(<Log state={log({ typing: true })} />);
    const skel = document.querySelector('.msg.skel');
    expect(skel).not.toBeNull();
    expect(skel?.getAttribute('aria-hidden')).toBe('true');
    expect(screen.getByText('The assistant is typing')).toBeTruthy();
  });
  it('fades in a reply that arrives, not the history that was there on load', () => {
    const first = { id: 'a', from: 'assistant' as const, text: 'First', secret: false };
    const { rerender } = render(<Log state={log({ items: [first] })} />);
    expect(screen.getByText('First').closest('.msg')?.className).not.toContain('enter');
    rerender(<Log state={log({ items: [first, { id: 'b', from: 'assistant' as const, text: 'Second', secret: false }] })} />);
    expect(screen.getByText('Second').closest('.msg')?.className).toContain('enter');
    expect(screen.getByText('First').closest('.msg')?.className).not.toContain('enter');
  });
  it('puts no feedback button on any answer: nothing is saved, so nothing is offered', () => {
    const items = [
      { id: 'a', from: 'assistant' as const, text: 'Answer', secret: false }, { id: 'b', from: 'you' as const, text: 'Question', secret: false },
    ];
    render(<Log state={log({ items })} />);
    expect(screen.queryByRole('button', { name: 'Helpful' })).toBeNull();
    expect(document.querySelector('.heart')).toBeNull();
  });
});

describe('the motion stylesheet', () => {
  it('has one reduced-motion block', () => {
    expect(css.match(/@media \(prefers-reduced-motion: reduce\)/g)).toHaveLength(1);
  });
  it('keeps the hold token, in tokens.css, equal to the hold time in code', () => {
    expect(tokens).toContain(`--dur-hold: ${String(HOLD_MS)}ms`);
    expect(css).not.toMatch(/^\s*--[\w-]+\s*:/m);
  });
  it('keeps no transform at rest on the magnet and the line cards', () => {
    expect(css).not.toMatch(/\.magnet\s*\{[^}]*transform:\s*(translate|perspective)/);
    expect(css).not.toMatch(/\.lines label\s*\{[^}]*transform:\s*(translate|perspective)/);
    expect(css).toMatch(/\.magnet\[data-near\]\s*\{[^}]*transform:\s*translate/);
    expect(css).toMatch(/\.lines label\[data-near\]\s*\{[^}]*transform:\s*perspective/);
  });
  it('keeps the selected tab visible in forced colours', () => {
    expect(css).toMatch(/@media \(forced-colors: active\)\s*\{[^}]*\.tabs button\[aria-selected=true\]\s*\{[^}]*border-bottom-color:\s*Highlight/);
  });
  it('has no rule left for removed controls', () => {
    expect(css).not.toMatch(/\.(heart|switch|pop|popwrap|xfield|xsearch)\b/);
  });
  it('uses no px except a hairline', () => {
    expect([...css.matchAll(/(?<![\w.-])(\d*\.?\d+)px\b/g)].filter((m) => Number(m[1]) > 1)).toEqual([]);
  });
});
