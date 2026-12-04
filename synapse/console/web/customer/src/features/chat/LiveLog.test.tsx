import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { initial, reduce, type Action, type State } from '../../state/machine';
import { mapFrame } from '../../transport/frames';
import { Log } from './Log';

const frames = (name: string, data: unknown): Action[] => mapFrame(name, JSON.stringify(data));
const run = (...actions: Action[]): State => actions.reduce(reduce, initial);
const started: Action = { type: 'started', ref: 'ab12cd34', channel: 'call' };

describe('live frames on the customer stream', () => {
  it('maps partial, speaking and the message seg and truncated; drops a bad partial', () => {
    expect(frames('partial', { role: 'assistant', seg: 'a1', rev: 2, text: 'Let me', held: false })).toEqual([{ type: 'partial', from: 'assistant', seg: 'a1', rev: 2, text: 'Let me', held: false }]);
    expect(frames('speaking', { role: 'caller', on: true })).toEqual([{ type: 'speaking', from: 'you', on: true }]);
    expect(frames('message', { seq: 3, role: 'assistant', text: 'Let me check.', seg: 'a1', truncated: true })[0]).toMatchObject({ seg: 'a1', truncated: true });
    expect(frames('partial', { role: 'assistant', seg: 'a1', text: 'x' })).toEqual([]);
  });

  it('keeps one partial per speaker, drops a stale rev, and swaps it for its final in one step', () => {
    let s = run(started, ...frames('partial', { role: 'assistant', seg: 'a1', rev: 2, text: 'Let me' }), ...frames('partial', { role: 'assistant', seg: 'a1', rev: 1, text: 'old' }));
    expect(s.partials.map((p) => p.text)).toEqual(['Let me']);
    s = frames('message', { seq: 3, role: 'assistant', text: 'Let me check.', seg: 'a1' }).reduce(reduce, s);
    expect(s.partials).toEqual([]);
    expect(s.items.at(-1)?.text).toBe('Let me check.');
    expect(frames('partial', { role: 'assistant', seg: 'a1', rev: 9, text: 'late' }).reduce(reduce, s).partials).toEqual([]);
  });

  it('ages a partial out 10 ticks after speaking goes off, never while speaking', () => {
    let s = run(started, { type: 'call', state: 'live' }, ...frames('speaking', { role: 'assistant', on: true }), ...frames('partial', { role: 'assistant', seg: 'a1', rev: 1, text: 'I' }));
    for (let i = 0; i < 12; i += 1) s = reduce(s, { type: 'tick' });
    expect(s.partials).toHaveLength(1);
    s = frames('speaking', { role: 'assistant', on: false }).reduce(reduce, s);
    for (let i = 0; i < 9; i += 1) s = reduce(s, { type: 'tick' });
    expect(s.partials).toHaveLength(1);
    expect(reduce(s, { type: 'tick' }).partials).toHaveLength(0);
  });
});

describe('the one log: live rows', () => {
  it('shows a partial with tag, dashed class and caret, as text only, with the held marker', () => {
    const s = run(started, ...frames('partial', { role: 'caller', seg: 'c1', rev: 1, text: 'my card <b>is</b>', held: true }));
    render(<Log state={s} />);
    const row = screen.getByTestId('live-partial');
    expect(row.className).toContain('partial');
    expect(within(row).getByText('Hearing')).toBeTruthy();
    expect(row.querySelector('.caret')).toBeTruthy();
    expect(row.querySelector('.b b')).toBeNull();
    expect(row.textContent).toContain('my card <b>is</b> (number being heard)');
  });

  it('shows Listening while you speak with no partial, and Paused while the call reconnects', () => {
    const view = render(<Log state={run(started, ...frames('speaking', { role: 'caller', on: true }))} />);
    expect(screen.getByTestId('live-listening').textContent).toBe('Listening. Your words appear when you pause.');
    view.rerender(<Log state={run(started, ...frames('partial', { role: 'assistant', seg: 'a1', rev: 1, text: 'one' }), { type: 'call', state: 'reconnecting' })} />);
    expect(within(screen.getByTestId('live-partial')).getByText('Paused')).toBeTruthy();
    expect(screen.getByTestId('live-partial').querySelector('.caret')).toBeNull();
  });

  it('marks a cut line where it stopped and reads each new final once, never a partial', () => {
    const base = run(started, ...frames('message', { seq: 1, role: 'caller', text: 'hello' }));
    const view = render(<Log state={base} />);
    const said = screen.getByTestId('live-said');
    expect(screen.getByRole('log').getAttribute('aria-live')).toBe('off');
    expect(said.textContent).toBe('');
    const partial = frames('partial', { role: 'assistant', seg: 'a1', rev: 1, text: 'Let me' }).reduce(reduce, base);
    view.rerender(<Log state={partial} />);
    expect(said.textContent).toBe('');
    const final = frames('message', { seq: 2, role: 'assistant', text: 'Let me check', seg: 'a1', truncated: true }).reduce(reduce, partial);
    view.rerender(<Log state={final} />);
    expect(said.textContent).toBe('Automated assistant: Let me check');
    expect(screen.getByText('Stopped here when you spoke')).toBeTruthy();
  });
});
