import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import css from './LiquidHeart.css?raw';
import { HeartMark } from './LiquidHeart';
import { Segmented } from './Segmented';

function Demo() {
  const [v, setV] = useState<'correct' | 'incorrect' | ''>('');
  return <Segmented label="Verdict" value={v} onChange={setV} options={[{ value: 'correct', label: 'Correct', mark: <HeartMark /> }, { value: 'incorrect', label: 'Incorrect' }]} />;
}

describe('HeartMark in the Correct verdict', () => {
  it('is paint inside the verdict button: the name stays Correct, no second control', async () => {
    const { container } = render(<Demo />);
    expect(screen.getAllByRole('button')).toHaveLength(2);
    const b = screen.getByRole('button', { name: 'Correct' });
    expect(b.querySelector('svg[aria-hidden="true"] .heart-fill')).not.toBeNull();
    expect(container.querySelector('.heart-mark')?.closest('button')).toBe(b);
    await userEvent.click(b);
    expect(b.getAttribute('aria-pressed')).toBe('true');
  });

  it('is not danger red and the wave runs once', () => {
    expect(css).not.toMatch(/danger/);
    expect(css).toMatch(/--verified/);
    expect(css).not.toMatch(/heart-wave var\(--dur-3\) var\(--ease\) [2-9]/);
  });
});
