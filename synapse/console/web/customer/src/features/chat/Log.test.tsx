import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { initial, reduce } from '../../state/machine';
import { mapFrame } from '../../transport/frames';
import { Log } from './Log';

const withPerson = (agent: string | null) => ({ ...initial, agent, items: [{ id: 's1', from: 'agent' as const, text: 'hello there', secret: false }] });

describe('a person line in the chat log', () => {
  it('says "A person" when no name is known', () => {
    render(<Log state={withPerson(null)} />);
    expect(screen.getByText('A person')).toBeTruthy();
  });
  it('says "A person" with a joined name too: the frames carry no name, so a name is only the fallback', () => {
    render(<Log state={withPerson('A colleague')} />);
    expect(screen.getByText('A person')).toBeTruthy();
  });
  it('shows a person frame from the stream as "A person"', () => {
    const [event] = mapFrame('message', JSON.stringify({ seq: 0, role: 'person', text: 'hello there', ts: 'x' }));
    expect(event).toMatchObject({ type: 'message', id: 's0', from: 'agent' });
    render(<Log state={reduce(reduce(initial, { type: 'started', ref: 'ab12cd34', channel: 'chat' }), event as never)} />);
    expect(screen.getByText('A person')).toBeTruthy();
    expect(screen.getByText('hello there')).toBeTruthy();
  });
});

describe('a log that changes height', () => {
  it('stays on the latest message when a form or alert below it grows', () => {
    let resized: () => void = vi.fn();
    vi.stubGlobal('ResizeObserver', class { constructor(cb: () => void) { resized = cb; } observe = vi.fn(); disconnect = vi.fn(); });
    const scrollTo = vi.fn();
    Object.defineProperty(HTMLElement.prototype, 'scrollTo', { configurable: true, value: scrollTo });
    render(<Log state={withPerson(null)} />);
    scrollTo.mockClear();
    resized();
    expect(scrollTo).toHaveBeenCalled();

    // a scroll event that arrives after the log shrank is not the reader scrolling up; moving up is
    const log = screen.getByRole('log');
    let top = 300;
    Object.defineProperties(log, { scrollHeight: { value: 500 }, clientHeight: { value: 100 }, scrollTop: { get: () => top } });
    fireEvent.scroll(log);
    scrollTo.mockClear();
    resized();
    expect(scrollTo).toHaveBeenCalled();
    top = 50;
    fireEvent.scroll(log);
    scrollTo.mockClear();
    resized();
    expect(scrollTo).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });
});
