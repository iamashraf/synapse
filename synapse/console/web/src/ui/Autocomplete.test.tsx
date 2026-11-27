import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { Autocomplete, type AutocompleteItem } from './Autocomplete';
import { PrimitivesProvider } from './popupLayer';

const all: AutocompleteItem[] = [
  { id: 'greet', label: 'Step greet (Say)', group: 'talk' },
  { id: 'ask', label: 'Step ask (Collect)', group: 'talk' },
  { id: 'freeze', label: 'Step freeze (Action)', group: 'act' },
];

function Harness({ inline = true, onPick = () => undefined }: { inline?: boolean; onPick?: (item: AutocompleteItem) => void }) {
  const [text, setText] = useState('');
  const shown = all.filter((i) => i.label.toLowerCase().includes(text.toLowerCase()));
  return (
    <PrimitivesProvider>
      <Autocomplete
        aria-label="Find a step"
        value={text}
        onValueChange={setText}
        items={shown}
        inline={inline}
        listLabel="Results"
        emptyText="No match."
        {...(inline ? { groups: [{ id: 'talk', label: 'Talk' }, { id: 'act', label: 'Act' }], onPick } : {})}
      />
    </PrimitivesProvider>
  );
}
const input = () => screen.getByRole('combobox', { name: 'Find a step' });
const active = () => document.getElementById(input().getAttribute('aria-activedescendant') ?? '')?.textContent;

describe('Autocomplete inline (Ctrl+K search, step palette)', () => {
  it('is a combobox over a named listbox in named groups, with the first result active', async () => {
    render(<Harness />);
    expect(screen.getByRole('listbox', { name: 'Results' })).toBeTruthy();
    expect(screen.getByRole('group', { name: 'Talk' })).toBeTruthy();
    expect(input().getAttribute('aria-expanded')).toBe('true');
    input().focus();
    await waitFor(() => { expect(active()).toBe('Step greet (Say)'); });
  });

  it('moves the active option with the arrows, keeps focus in the input, and Enter picks it', async () => {
    const user = userEvent.setup();
    const onPick = vi.fn();
    render(<Harness onPick={onPick} />);
    await user.click(input());
    await user.keyboard('{ArrowDown}');
    await waitFor(() => { expect(active()).toBe('Step ask (Collect)'); });
    expect(document.activeElement).toBe(input());
    await user.keyboard('{Enter}');
    expect(onPick).toHaveBeenCalledWith(expect.objectContaining({ id: 'ask' }));
  });

  it('filters as you type and says when nothing matches', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.type(input(), 'freeze');
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['Step freeze (Action)']);
    await user.clear(input());
    await user.type(input(), 'zzz');
    expect(screen.queryAllByRole('option')).toHaveLength(0);
    expect(screen.getByText('No match.')).toBeTruthy();
  });

  it('picks with a click', async () => {
    const user = userEvent.setup();
    const onPick = vi.fn();
    render(<Harness onPick={onPick} />);
    await user.click(screen.getByRole('option', { name: 'Step freeze (Action)' }));
    expect(onPick).toHaveBeenCalledWith(expect.objectContaining({ id: 'freeze' }));
  });
});

describe('Autocomplete popup (sign-in recent usernames)', () => {
  it('opens on typing, ArrowDown and Enter fill the value, Escape closes with focus kept; no <style>', async () => {
    const user = userEvent.setup();
    render(<Harness inline={false} />);
    expect(screen.queryByRole('listbox')).toBeNull();
    await user.type(input(), 'step');
    await screen.findByRole('listbox');
    await user.keyboard('{ArrowDown}');
    await waitFor(() => { expect(active()).toBe('Step greet (Say)'); });
    await user.keyboard('{Enter}');
    expect((input() as HTMLInputElement).value).toBe('Step greet (Say)');
    await user.keyboard('{Escape}');
    await waitFor(() => { expect(screen.queryByRole('listbox')).toBeNull(); });
    expect(document.activeElement).toBe(input());
    expect(document.querySelectorAll('style:not([data-vite-dev-id])').length).toBe(0);
  });
});
