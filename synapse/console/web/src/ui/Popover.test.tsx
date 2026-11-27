import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { Popover } from './Popover';
import { PrimitivesProvider } from './popupLayer';

function setup() {
  render(
    <PrimitivesProvider>
      <Popover label="Profile" trigger={<button type="button">Ines</button>}>
        <button type="button">Sign out</button>
      </Popover>
      <p>outside</p>
    </PrimitivesProvider>,
  );
  return screen.getByRole('button', { name: 'Ines' });
}

describe('Popover', () => {
  it('opens a named dialog, moves focus in, and Escape closes it with focus back on the trigger', async () => {
    const user = userEvent.setup();
    const trigger = setup();
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    trigger.focus();
    await user.keyboard('{Enter}');
    const panel = await screen.findByRole('dialog', { name: 'Profile' });
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    expect(panel.contains(document.activeElement)).toBe(true);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it('closes on an outside click', async () => {
    const user = userEvent.setup();
    const trigger = setup();
    await user.click(trigger);
    await screen.findByRole('dialog');
    await user.click(screen.getByText('outside'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.querySelectorAll('style:not([data-vite-dev-id])').length).toBe(0);
  });
});
