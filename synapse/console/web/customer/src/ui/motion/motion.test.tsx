import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Composer } from '../../features/chat/Composer';
import { Log } from '../../features/chat/Log';
import { initial } from '../../state/machine';
import { ExpandSearch } from './ExpandSearch';
import { HelpfulHeart } from './HelpfulHeart';
import { HOLD_MS, HoldConfirm } from './HoldConfirm';
import { useFinePointer, useReducedMotion } from './media';
import { OriginPopover } from './OriginPopover';
import { MAGNET_MAX_REM, TILT_MAX_DEG, useMagnet, useTilt } from './pointerFx';
import { ProgressButton } from './ProgressButton';
import { Switch } from './Switch';
import css from './motion.css?raw';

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

beforeEach(() => { vi.unstubAllGlobals(); });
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
  const labels = { idle: 'Send', sending: 'Sending', delivered: 'Delivered', answered: 'Answered' };
  it('shows the real phase: label, bar segments, busy and one polite line', () => {
    const { rerender } = render(<ProgressButton phase="idle" order={order} labels={labels} />);
    const button = screen.getByRole('button', { name: 'Send' });
    expect(button.querySelectorAll('.pbar i.on')).toHaveLength(0);
    rerender(<ProgressButton phase="sending" order={order} labels={labels} />);
    expect(screen.getByRole('button', { name: 'Sending' })).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByRole('status')).toHaveTextContent('Sending');
    rerender(<ProgressButton phase="answered" order={order} labels={labels} />);
    const done = screen.getByRole('button', { name: 'Answered' });
    expect(done.querySelectorAll('.pbar i.on')).toHaveLength(3);
    expect(done.hasAttribute('aria-busy')).toBe(false);
  });
});

describe('the composer send button', () => {
  it('goes Sending, Delivered, Answered from real events, and back to Send when the send fails', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    media(mouse);
    let finish: (ok: boolean) => void = () => undefined;
    const onSend = vi.fn(() => new Promise<boolean>((res) => { finish = res; }));
    const { rerender } = render(<Composer chips={false} replies={0} onSend={onSend} />);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await user.type(screen.getByLabelText('Message'), 'hello');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    expect(screen.getByRole('button', { name: 'Sending' })).toBeTruthy();
    await act(async () => { finish(true); await Promise.resolve(); });
    expect(screen.getByRole('button', { name: 'Delivered' })).toBeTruthy();
    rerender(<Composer chips={false} replies={1} onSend={onSend} />);
    expect(screen.getByRole('button', { name: 'Answered' })).toBeTruthy();
    act(() => { vi.advanceTimersByTime(4000); });
    expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy();

    await user.type(screen.getByLabelText('Message'), 'again');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await act(async () => { finish(false); await Promise.resolve(); });
    expect(screen.getByRole('button', { name: 'Send' })).toBeTruthy();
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
  it('confirms at once on one press with reduced motion', async () => {
    media({ [REDUCED]: true });
    const { onConfirm, button } = setup();
    await userEvent.setup().click(button);
    expect(onConfirm).toHaveBeenCalledOnce();
  });
  it('names its hint for screen readers', () => {
    const { button } = setup();
    expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent('Hold for a second');
  });
});

describe('switch', () => {
  it('is a labelled switch that toggles by click, Space and Enter', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const { rerender } = render(<Switch checked={false} onChange={onChange}>Captions</Switch>);
    const sw = screen.getByRole('switch', { name: 'Captions' });
    expect(sw).toHaveAttribute('aria-checked', 'false');
    await user.click(sw);
    expect(onChange).toHaveBeenLastCalledWith(true);
    sw.focus();
    await user.keyboard(' ');
    await user.keyboard('{Enter}');
    expect(onChange).toHaveBeenCalledTimes(3);
    rerender(<Switch checked onChange={onChange}>Captions</Switch>);
    expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'true');
  });
});

describe('origin-aware popover', () => {
  it('opens from its button, sets the origin from the button, and closes on Escape with focus back', async () => {
    const user = userEvent.setup();
    render(<OriginPopover label="Line menu"><p>Inside</p></OriginPopover>);
    const button = screen.getByRole('button', { name: 'Line menu' });
    expect(button).toHaveAttribute('aria-expanded', 'false');
    const spy = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function box(this: HTMLElement) { return (this.classList.contains('pop') ? { left: 100, top: 140, width: 200, height: 100 } : { left: 100, top: 100, width: 100, height: 40 }) as DOMRect; });
    await user.click(button);
    spy.mockRestore();
    expect(button).toHaveAttribute('aria-expanded', 'true');
    const pop = screen.getByRole('group', { name: 'Line menu' });
    expect(pop.style.getPropertyValue('--origin')).toBe('25% 0%');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('group')).toBeNull();
    expect(document.activeElement).toBe(button);
  });
  it('closes on a press outside', async () => {
    const user = userEvent.setup();
    render(<><OriginPopover label="Line menu"><p>Inside</p></OriginPopover><p>Elsewhere</p></>);
    await user.click(screen.getByRole('button', { name: 'Line menu' }));
    await user.click(screen.getByText('Inside'));
    expect(screen.getByRole('group')).toBeTruthy();
    await user.click(screen.getByText('Elsewhere'));
    expect(screen.queryByRole('group')).toBeNull();
  });
});

describe('search expand', () => {
  it('opens from a labelled button, filters, and Escape clears, closes and returns focus', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const { rerender } = render(<ExpandSearch label="Filter lines" value="" onChange={onChange} />);
    expect(screen.getByRole('button', { name: 'Filter lines' })).toHaveAttribute('aria-expanded', 'false');
    await user.click(screen.getByRole('button', { name: 'Filter lines' }));
    const box = screen.getByRole('searchbox', { name: 'Filter lines' });
    expect(document.activeElement).toBe(box);
    await user.type(box, 'c');
    expect(onChange).toHaveBeenLastCalledWith('c');
    rerender(<ExpandSearch label="Filter lines" value="c" onChange={onChange} />);
    await user.keyboard('{Escape}');
    expect(onChange).toHaveBeenLastCalledWith('');
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Filter lines' }));
  });
  it('stays open while it holds text', () => {
    render(<ExpandSearch label="Filter lines" value="card" onChange={() => undefined} />);
    expect(screen.getByRole('searchbox')).toBeTruthy();
  });
});

describe('liquid heart', () => {
  it('toggles aria-pressed, keeps its name, and reports the change', async () => {
    const onChange = vi.fn();
    render(<HelpfulHeart label="Helpful" onChange={onChange} />);
    const heart = screen.getByRole('button', { name: 'Helpful' });
    expect(heart).toHaveAttribute('aria-pressed', 'false');
    await userEvent.setup().click(heart);
    expect(heart).toHaveAttribute('aria-pressed', 'true');
    expect(onChange).toHaveBeenLastCalledWith(true);
    fireEvent.click(heart);
    expect(heart).toHaveAttribute('aria-pressed', 'false');
  });
  it('gives each heart its own clip path', () => {
    render(<><HelpfulHeart label="Helpful" /><HelpfulHeart label="Helpful" /></>);
    const ids = [...document.querySelectorAll('clipPath')].map((c) => c.id);
    expect(new Set(ids).size).toBe(2);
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
    fireEvent.pointerMove(window, { clientX: 900, clientY: 900 });
    expect(button.style.getPropertyValue('--mx')).toBe('');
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
    fireEvent.pointerLeave(card);
    expect(card.style.getPropertyValue('--ry')).toBe('');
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
  it('puts the heart on assistant answers only', () => {
    const items = [
      { id: 'a', from: 'assistant' as const, text: 'Answer', secret: false }, { id: 'b', from: 'you' as const, text: 'Question', secret: false },
      { id: 'c', from: 'agent' as const, text: 'Person', secret: false }, { id: 'd', from: 'assistant' as const, text: 'Cut', secret: false, truncated: true },
    ];
    render(<Log state={log({ items })} />);
    expect(screen.getAllByRole('button', { name: 'Helpful' })).toHaveLength(1);
  });
});

describe('the motion stylesheet', () => {
  it('has one reduced-motion block', () => {
    expect(css.match(/@media \(prefers-reduced-motion: reduce\)/g)).toHaveLength(1);
  });
  it('keeps the hold token equal to the hold time in code', () => {
    expect(css).toContain(`--dur-hold: ${String(HOLD_MS)}ms`);
  });
  it('uses no px except a hairline', () => {
    expect([...css.matchAll(/(?<![\w.-])(\d*\.?\d+)px\b/g)].filter((m) => Number(m[1]) > 1)).toEqual([]);
  });
});
