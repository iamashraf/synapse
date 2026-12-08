import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { pickOption } from '@/test/pick';
import { Dialog } from './Dialog';
import { Field } from './Field';
import { PrimitivesProvider } from './popupLayer';
import { Select, type SelectOption } from './Select';

const reasons: SelectOption[] = [
  { value: '', label: 'None' },
  { value: 'break', label: 'Break' },
  { value: 'lunch', label: 'Lunch' },
  { value: 'meeting', label: 'Meeting', disabled: true },
  { value: 'training', label: 'Training' },
];

function Harness({ onChange = () => undefined, initial = 'break', locked = false, disabled = false }: { onChange?: (v: string) => void; initial?: string; locked?: boolean; disabled?: boolean }) {
  const [value, setValue] = useState(initial);
  return (
    <PrimitivesProvider>
      <span id="why">Read only: not the latest version.</span>
      <Field label="Reason" hint="Shown to your supervisor.">
        {(c) => (
          <Select
            {...c}
            {...(locked ? { 'aria-disabled': true as const, 'aria-describedby': `${c['aria-describedby'] ?? ''} why` } : {})}
            disabled={disabled}
            options={reasons}
            value={value}
            onValueChange={(v) => { setValue(v); onChange(v); }}
          />
        )}
      </Field>
    </PrimitivesProvider>
  );
}

const trigger = () => screen.getByRole('combobox', { name: 'Reason' });
const highlighted = () => screen.getByRole('listbox').querySelector('[data-highlighted]')?.textContent;

describe('Select', () => {
  it('is a combobox named by its Field label and described by the hint, showing the chosen label', () => {
    render(<Harness />);
    expect(trigger().textContent).toContain('Break');
    expect(trigger().getAttribute('aria-describedby')).toBe(screen.getByText('Shown to your supervisor.').id);
    expect(trigger().getAttribute('aria-expanded')).toBe('false');
  });

  it('with no options says None available and stays locked', () => {
    render(<PrimitivesProvider><Select aria-label="Line" options={[]} value="" onValueChange={() => undefined} /></PrimitivesProvider>);
    const trigger = screen.getByRole('combobox', { name: 'Line' });
    expect(trigger.textContent).toContain('None available');
    expect(trigger.getAttribute('aria-disabled')).toBe('true');
  });

  it('shows the label of an empty-string value, not a placeholder', () => {
    render(<Harness initial="" />);
    expect(trigger().textContent).toContain('None');
  });

  it('opens on Enter, moves with arrows, Home and End, skips a disabled option, picks with Enter and returns focus', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    trigger().focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('listbox');
    await waitFor(() => { expect(highlighted()).toContain('Break'); });
    await user.keyboard('{ArrowDown}');
    await waitFor(() => { expect(highlighted()).toContain('Lunch'); });
    await user.keyboard('{ArrowDown}');
    await waitFor(() => { expect(highlighted()).toContain('Meeting'); });
    await user.keyboard('{Enter}');
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole('listbox')).toBeTruthy();
    await user.keyboard('{Home}');
    await waitFor(() => { expect(highlighted()).toContain('None'); });
    await user.keyboard('{End}');
    await waitFor(() => { expect(highlighted()).toContain('Training'); });
    await user.keyboard('{Enter}');
    expect(onChange).toHaveBeenLastCalledWith('training');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(document.activeElement).toBe(trigger());
    expect(trigger().textContent).toContain('Training');
  });

  it('moves by typeahead and closes on Escape without a change, focus back on the trigger', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    trigger().focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('listbox');
    await user.keyboard('t');
    await waitFor(() => { expect(highlighted()).toContain('Training'); });
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(trigger());
  });

  it('marks the disabled option and the selected one', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(trigger());
    const list = await screen.findByRole('listbox');
    expect(within(list).getByRole('option', { name: 'Meeting' }).getAttribute('aria-disabled')).toBe('true');
    expect(within(list).getByRole('option', { name: 'Break' }).getAttribute('aria-selected')).toBe('true');
  });

  it('picks by value with the shared test helper', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    await pickOption(user, trigger(), 'lunch');
    expect(onChange).toHaveBeenCalledWith('lunch');
    await pickOption(user, trigger(), '');
    expect(onChange).toHaveBeenLastCalledWith('');
  });

  it('locked: a focusable trigger that says why and never opens a list', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Harness locked onChange={onChange} />);
    const t = trigger();
    expect(t.getAttribute('aria-disabled')).toBe('true');
    expect(t.getAttribute('aria-describedby')).toContain('why');
    expect(t.textContent).toContain('Break');
    t.focus();
    expect(document.activeElement).toBe(t);
    await user.keyboard('{Enter}');
    await user.keyboard('{ArrowDown}');
    await user.click(t);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
    expect(document.querySelector('[role="listbox"]')).toBeNull();
    expect(t.getAttribute('aria-expanded')).toBe('false');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('disabled: not focusable and never opens', async () => {
    const user = userEvent.setup();
    render(<Harness disabled />);
    await user.click(trigger());
    expect(screen.queryByRole('listbox')).toBeNull();
    await user.tab();
    expect(document.activeElement).not.toBe(trigger());
  });

  it('inside a Dialog, portals into the <dialog> and Escape closes only the list', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(
      <PrimitivesProvider>
        <Dialog open title="Go away" onClose={onClose}>
          <Field label="Reason">{(c) => <Select {...c} options={reasons} value="break" onValueChange={() => undefined} />}</Field>
        </Dialog>
      </PrimitivesProvider>,
    );
    await user.click(trigger());
    const list = await screen.findByRole('listbox');
    expect(list.closest('dialog')).not.toBeNull();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('writes no <style> element (the CSP is style-src self)', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(trigger());
    await screen.findByRole('listbox');
    await act(async () => { await Promise.resolve(); });
    expect(document.querySelectorAll('style:not([data-vite-dev-id])').length).toBe(0);
  });
});
