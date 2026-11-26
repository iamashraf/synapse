import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { LazyAutocomplete } from './LazyAutocomplete';
import { PrimitivesProvider } from './popupLayer';

describe('LazyAutocomplete', () => {
  it('shows a plain input with the same value until the combobox chunk loads, then the combobox keeps the value and the focus', async () => {
    render(<PrimitivesProvider><LazyAutocomplete aria-label="Username" value="ar" onValueChange={() => undefined} items={[{ id: 'ari', label: 'ari' }]} /></PrimitivesProvider>);
    const early = screen.getByRole('textbox', { name: 'Username' }); // a fresh module graph per test file: the chunk is not loaded yet
    expect((early as HTMLInputElement).value).toBe('ar');
    expect(early.className).toBe('in');
    early.focus();
    const box = await screen.findByRole('combobox', { name: 'Username' });
    expect((box as HTMLInputElement).value).toBe('ar');
    expect(document.activeElement).toBe(box);
  });
});
