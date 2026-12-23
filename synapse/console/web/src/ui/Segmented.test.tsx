import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { Segmented } from './Segmented';
import css from './Segmented.css?raw';

describe('Segmented', () => {
  it('marks the pressed option with a system-colour outline in forced colours', () => {
    expect(css).toMatch(/@media \(forced-colors: active\)[^{]*\{[^}]*aria-pressed="true"[^}]*outline:[^;}]*Highlight/);
  });
  it('is a labelled group of toggle buttons with one pressed', async () => {
    const onChange = vi.fn();
    render(
      <Segmented
        label="Density"
        value="comfortable"
        options={[
          { value: 'comfortable', label: 'Comfortable' },
          { value: 'compact', label: 'Compact' },
        ]}
        onChange={onChange}
      />,
    );
    expect(screen.getByRole('group', { name: 'Density' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Comfortable' }).getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: 'Compact' }));
    expect(onChange).toHaveBeenCalledWith('compact');
  });
});
