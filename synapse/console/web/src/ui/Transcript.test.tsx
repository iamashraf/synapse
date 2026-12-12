import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Transcript, type Turn } from './Transcript';
import { transcriptTestIds } from './transcriptTestIds';

describe('Transcript: unknown speaker', () => {
  it('shows an "other" label in the neutral style, text through UntrustedText', () => {
    render(<Transcript turns={[{ at: null, who: 'other', text: 'beep' }]} />);
    const turn = screen.getByTestId(transcriptTestIds.turn);
    expect(turn.getAttribute('data-who')).toBe('other');
    expect(turn.className).toContain('system');
    expect(within(turn).getByText('other')).toBeTruthy();
    expect(within(turn).getByText('beep').closest('.untrusted')).toBeTruthy();
  });
});

describe('Transcript: a person line', () => {
  it('is labelled with the name of who said it, else the generic label', () => {
    render(<Transcript turns={[{ at: null, who: 'person', text: 'Hi, this is Ann', person: 'ann' }, { at: null, who: 'person', text: 'still here' }]} />);
    const turns = screen.getAllByTestId(transcriptTestIds.turn);
    expect(turns.map((t) => t.querySelector('b')?.textContent)).toEqual(['ann', 'Staff']);
    expect(turns.every((t) => t.classList.contains('human') && !t.classList.contains('ai'))).toBe(true);
  });
});

describe('Transcript: interrupted line', () => {
  it('says where it stopped, visibly, and never anything about an unspoken rest', () => {
    render(<Transcript turns={[{ at: null, who: 'agent', text: 'I can explain', truncated: true }, { at: null, who: 'caller', text: 'well…' }]} />);
    const cuts = screen.getAllByTestId(transcriptTestIds.cut);
    expect(cuts).toHaveLength(1);
    expect(cuts[0]?.textContent).toBe('Stopped here: the caller spoke');
    expect(cuts[0]?.querySelector('.sr')).toBeNull();
    expect(cuts[0]?.className).toContain('xs');
    expect(screen.queryByText(/not said/i)).toBeNull();
  });
});

describe('Transcript: live lines', () => {
  const finals: Turn[] = [{ at: '2026-12-02T10:41:30Z', who: 'caller', text: 'my card' }];

  it('marks a partial three ways (tag, dashed spine class, caret) and renders markup as text', () => {
    render(<Transcript turns={finals} partials={[{ who: 'agent', text: 'I can see <b>a payment</b>', held: false }]} />);
    const row = screen.getByTestId(transcriptTestIds.partial);
    expect(row.className).toContain('partial');
    expect(within(row).getByText('Speaking')).toBeTruthy();
    expect(row.querySelector('.transcript-caret')?.getAttribute('aria-hidden')).toBe('true');
    expect(row.querySelector('b')?.tagName).toBe('B');
    expect(within(row).getByText('I can see <b>a payment</b>').closest('.untrusted')).toBeTruthy();
  });

  it('tags a caller partial Hearing and shows only the neutral marker for a held tail', () => {
    render(<Transcript turns={finals} partials={[{ who: 'caller', text: 'the number is', held: true }]} />);
    const row = screen.getByTestId(transcriptTestIds.partial);
    expect(within(row).getByText('Hearing')).toBeTruthy();
    expect(row.textContent).toContain('the number is (number being heard)');
  });

  it('shows the speaking row only while the caller talks with no partial', () => {
    const view = render(<Transcript turns={finals} callerSpeaking />);
    expect(screen.getByTestId(transcriptTestIds.listening).textContent).toBe('Caller is speaking. Words appear when they pause.');
    view.rerender(<Transcript turns={finals} callerSpeaking partials={[{ who: 'caller', text: 'so', held: false }]} />);
    expect(screen.queryByTestId(transcriptTestIds.listening)).toBeNull();
  });

  it('pauses while stale: Paused tag, no caret, dimmed log, the time of the last line', () => {
    render(<Transcript turns={finals} stale partials={[{ who: 'agent', text: 'one moment', held: false }]} />);
    const row = screen.getByTestId(transcriptTestIds.partial);
    expect(within(row).getByText('Paused')).toBeTruthy();
    expect(row.querySelector('.transcript-caret')).toBeNull();
    expect(screen.getByRole('log').className).toContain('stale');
    expect(screen.getByText(/^Reconnecting\. Showing lines up to /)).toBeTruthy();
  });

  it('announces one new final with its speaker, never a partial, never the first list', () => {
    const view = render(<Transcript turns={finals} />);
    const region = screen.getByTestId(transcriptTestIds.announce);
    expect(region.getAttribute('aria-live')).toBe('polite');
    expect(screen.getByRole('log').getAttribute('aria-live')).toBe('off');
    expect(region.textContent).toBe('');
    view.rerender(<Transcript turns={finals} partials={[{ who: 'agent', text: 'I can', held: false }]} />);
    expect(region.textContent).toBe('');
    view.rerender(<Transcript turns={[...finals, { at: null, who: 'agent', text: 'I can help.' }]} />);
    expect(region.textContent).toBe('AI: I can help.');
    view.rerender(<Transcript turns={[...finals, { at: null, who: 'agent', text: 'I can help.' }, { at: null, who: 'caller', text: 'a' }, { at: null, who: 'caller', text: 'b' }]} />);
    expect(region.textContent).toBe('AI: I can help.');
  });

  it('a partial does not count as a new turn', () => {
    const view = render(<Transcript turns={finals} />);
    view.rerender(<Transcript turns={finals} partials={[{ who: 'agent', text: 'x', held: false }]} />);
    expect(screen.queryByRole('button', { name: /new turn/ })).toBeNull();
  });
});
