import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { Menu } from './Menu';
import { PrimitivesProvider } from './popupLayer';

function setup(blocked?: string) {
  const start = vi.fn();
  const dup = vi.fn();
  const del = vi.fn();
  render(
    <PrimitivesProvider>
      <Menu label="Step actions" items={[{ label: 'Make start step', onSelect: start, blocked }, { label: 'Duplicate step', onSelect: dup }, { label: 'Delete step', onSelect: del, danger: true }]} />
    </PrimitivesProvider>,
  );
  return { start, dup, del, trigger: screen.getByRole('button', { name: 'Step actions' }) };
}
const focused = () => document.activeElement?.textContent;
/** Base UI moves focus into the menu after the open renders: wait for it before sending the next key. */
const openByKeyboard = async (user: ReturnType<typeof userEvent.setup>, trigger: HTMLElement) => {
  trigger.focus();
  await user.keyboard('{Enter}');
  await waitFor(() => { expect(screen.getByRole('menu').contains(document.activeElement)).toBe(true); });
};

describe('Menu', () => {
  it('opens from the keyboard on the first item; arrows wrap, Home and End jump, typeahead finds, Escape returns focus', async () => {
    const user = userEvent.setup();
    const { trigger } = setup();
    expect(trigger.getAttribute('aria-haspopup')).toBe('menu');
    trigger.focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('menu', { name: 'Step actions' })).toBeTruthy();
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    expect(focused()).toBe('Make start step');
    await user.keyboard('{ArrowDown}');
    expect(focused()).toBe('Duplicate step');
    await user.keyboard('{End}');
    expect(focused()).toBe('Delete step');
    await user.keyboard('{Home}');
    expect(focused()).toBe('Make start step');
    await user.keyboard('d');
    expect(focused()).toBe('Duplicate step');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it('runs an item on Enter and closes', async () => {
    const user = userEvent.setup();
    const { trigger, dup } = setup();
    await openByKeyboard(user, trigger);
    await user.keyboard('{ArrowDown}');
    await user.keyboard('{Enter}');
    expect(dup).toHaveBeenCalledOnce();
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('a blocked item stays focusable, is aria-disabled, says why and does not run', async () => {
    const user = userEvent.setup();
    const { trigger, start } = setup('Already the start step.');
    await openByKeyboard(user, trigger);
    await user.keyboard('{Home}');
    const item = screen.getByRole('menuitem', { name: 'Make start step' });
    expect(document.activeElement).toBe(item);
    expect(item.getAttribute('aria-disabled')).toBe('true');
    expect(document.getElementById(item.getAttribute('aria-describedby') ?? '')?.textContent).toContain('Already the start step.');
    await user.keyboard('{Enter}');
    await user.click(item);
    expect(start).not.toHaveBeenCalled();
  });

  it('is portaled out of its container and writes no <style>', async () => {
    const user = userEvent.setup();
    const { trigger } = setup();
    await user.click(trigger);
    const menu = await screen.findByRole('menu');
    expect(trigger.parentElement?.contains(menu)).toBe(false);
    expect(document.querySelectorAll('style:not([data-vite-dev-id])').length).toBe(0);
  });

  it('puts destructive items last, below a divider, and a text label makes a labelled trigger', async () => {
    const user = userEvent.setup();
    render(
      <PrimitivesProvider>
        <Menu label="More actions for v2" text="More" items={[{ label: 'Retire', onSelect: vi.fn(), danger: true }, { label: 'Roll back to this', onSelect: vi.fn() }]} />
      </PrimitivesProvider>,
    );
    const trigger = screen.getByRole('button', { name: 'More actions for v2' });
    expect(trigger.textContent).toBe('More');
    await openByKeyboard(user, trigger);
    expect(screen.getAllByRole('menuitem').map((item) => item.textContent)).toEqual(['Roll back to this', 'Retire']);
    expect(focused()).toBe('Roll back to this');
    expect(screen.getByRole('separator')).toBeTruthy();
  });
});
