import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Transcript } from './Transcript';

describe('citations on the staff transcript', () => {
  it('lists the documents an AI line cited, and nothing on a line that cited none', () => {
    render(<Transcript turns={[
      { at: null, who: 'agent', text: 'It costs 15 pounds.', sources: [{ document: 'Card fees', headingPath: 'Fees > SWIFT', effectiveDate: '2026-01-01' }] },
      { at: null, who: 'caller', text: 'Thanks.' },
    ]} />);
    expect(screen.getAllByRole('list', { name: 'Sources cited' })).toHaveLength(1);
    expect(screen.getByRole('list', { name: 'Sources cited' }).textContent).toContain('Card fees · Fees > SWIFT · 2026-01-01');
  });
});
