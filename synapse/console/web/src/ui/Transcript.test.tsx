import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Transcript } from './Transcript';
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

describe('Transcript: interrupted line', () => {
  it('shows the word visibly (not screen-reader-only), apart from a caller\'s own ellipsis', () => {
    render(<Transcript turns={[{ at: null, who: 'agent', text: 'I can explain', truncated: true }, { at: null, who: 'caller', text: 'well\u2026' }]} />);
    const cuts = screen.getAllByTestId(transcriptTestIds.cut);
    expect(cuts).toHaveLength(1);
    expect(cuts[0]?.textContent).toBe('\u2026 interrupted');
    expect(cuts[0]?.querySelector('.sr')).toBeNull();
    expect(cuts[0]?.className).toContain('xs');
  });
});
