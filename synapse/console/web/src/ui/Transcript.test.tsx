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
