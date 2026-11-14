import { render, screen } from '@testing-library/react';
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

  it('can be dismissed with Escape while it shows', async () => {
    render(
      <Tooltip text="Hint">
        <button type="button">Go</button>
      </Tooltip>,
    );
    await userEvent.tab();
    const wrapper = screen.getByRole('button').parentElement;
    expect(wrapper?.hasAttribute('data-dismissed')).toBe(false);
    await userEvent.keyboard('{Escape}');
    expect(wrapper?.hasAttribute('data-dismissed')).toBe(true);
  });
});
