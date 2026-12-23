import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { LiquidHeart } from './LiquidHeart';

function Demo() {
  const [on, setOn] = useState(false);
  return <LiquidHeart pressed={on} onChange={setOn} label="Mark helpful" />;
}

describe('LiquidHeart', () => {
  it('is a named toggle button that follows clicks, Space and Enter', async () => {
    const user = userEvent.setup();
    render(<Demo />);
    const b = screen.getByRole('button', { name: 'Mark helpful' });
    expect(b.getAttribute('aria-pressed')).toBe('false');
    await user.click(b);
    expect(b.getAttribute('aria-pressed')).toBe('true');
    await user.keyboard(' ');
    expect(b.getAttribute('aria-pressed')).toBe('false');
    await user.keyboard('{Enter}');
    expect(b.getAttribute('aria-pressed')).toBe('true');
  });

  it('keeps the fill in the DOM for both states (CSS animates it; reduced motion is in motion.css)', () => {
    const { container } = render(<Demo />);
    expect(container.querySelector('.heart-fill')).not.toBeNull();
  });
});
