import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Avatar, initials } from './Avatar';
import { Badge, Pill } from './Pill';

describe('Pill', () => {
  it('is a colour, an icon and a word', () => {
    const { container } = render(<Pill tone="verified">Level 1</Pill>);
    const pill = screen.getByText('Level 1');
    expect(pill.className).toContain('tone-verified');
    expect(container.querySelector('svg')?.getAttribute('aria-hidden')).toBe('true');
  });

  it('can be solid', () => {
    render(
      <Pill tone="live" emphasis="solid">
        Live
      </Pill>,
    );
    expect(screen.getByText('Live').className).toContain('solid');
  });
});

describe('Badge', () => {
  it('shows the count and caps it at 99+', () => {
    const { rerender } = render(<Badge count={24} />);
    expect(screen.getByText('24')).toBeTruthy();
    rerender(<Badge count={240} />);
    expect(screen.getByText('99+')).toBeTruthy();
  });
});

describe('Avatar', () => {
  it('names the person and the presence in words, not just a dot colour', () => {
    render(<Avatar kind="person" name="Ava Agent" presence="away" />);
    expect(screen.getByRole('img', { name: 'Ava Agent, away' }).textContent).toBe('AA');
  });

  it('marks an AI specialist as one', () => {
    render(<Avatar kind="ai" name="Lost-card" />);
    expect(screen.getByRole('img', { name: 'Lost-card, AI specialist' })).toBeTruthy();
  });

  it('builds initials from the first two words', () => {
    expect(initials('Sol Supervisor Third')).toBe('SS');
    expect(initials('  ')).toBe('');
  });
});
