import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { Tooltip } from './Tooltip';

describe('Tooltip', () => {
  it('describes its control and is not the control name', () => {
    render(
      <Tooltip text="Hold, Alt H">
        <button type="button">Hold</button>
      </Tooltip>,
    );
    const button = screen.getByRole('button', { name: 'Hold' });
    expect(button.getAttribute('aria-describedby')).toBe(screen.getByRole('tooltip', { hidden: true }).id);
    expect(screen.getByRole('tooltip', { hidden: true }).textContent).toBe('Hold, Alt H');
  });

  it('shows on focus after a delay, portaled out of the trigger, and Escape hides it (WCAG 1.4.13)', async () => {
    render(
      <Tooltip text="Hint">
        <button type="button">Go</button>
      </Tooltip>,
    );
    await userEvent.tab();
    await waitFor(() => { expect(document.querySelector('.tip-pop')).not.toBeNull(); });
    const pop = document.querySelector('.tip-pop');
    expect(pop?.textContent).toBe('Hint');
    expect(pop?.getAttribute('aria-hidden')).toBe('true'); // the description is the always-present role=tooltip span
    expect(screen.getByRole('button').parentElement?.contains(pop ?? null)).toBe(false);
    await userEvent.keyboard('{Escape}');
    await waitFor(() => { expect(document.querySelector('.tip-pop')).toBeNull(); });
  });

  it('keeps the child its own describedby target and accessible name', () => {
    render(
      <Tooltip text="Copy the id">
        <button type="button" aria-describedby="other">c</button>
      </Tooltip>,
    );
    expect(screen.getByRole('button', { name: 'c' }).getAttribute('aria-describedby')).toBe(screen.getByRole('tooltip', { hidden: true }).id);
  });
});
