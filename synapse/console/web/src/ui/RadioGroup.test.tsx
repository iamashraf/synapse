import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { PrimitivesProvider } from './popupLayer';
import { RadioGroup } from './RadioGroup';

function Harness() {
  const [value, setValue] = useState<'yes' | 'partly' | 'no' | null>(null);
  return (
    <PrimitivesProvider>
      <span id="tone">Tone</span>
      <RadioGroup labelledBy="tone" value={value} onChange={setValue} options={[{ value: 'yes', label: 'Yes' }, { value: 'partly', label: 'Partly' }, { value: 'no', label: 'No' }]} />
    </PrimitivesProvider>
  );
}
const radio = (name: string) => screen.getByRole('radio', { name });

describe('RadioGroup', () => {
  it('is a named radiogroup with one tab stop; arrows move and check, wrapping; a click checks', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    expect(screen.getByRole('radiogroup', { name: 'Tone' })).toBeTruthy();
    expect(screen.getAllByRole('radio').every((r) => r.getAttribute('aria-checked') === 'false')).toBe(true);
    await user.tab();
    expect(document.activeElement).toBe(radio('Yes'));
    await user.keyboard('{ArrowRight}');
    expect(radio('Partly').getAttribute('aria-checked')).toBe('true');
    expect(document.activeElement).toBe(radio('Partly'));
    await user.keyboard('{ArrowLeft}{ArrowLeft}');
    expect(radio('No').getAttribute('aria-checked')).toBe('true');
    await user.tab();
    expect(screen.getAllByRole('radio').includes(document.activeElement as HTMLElement)).toBe(false);
    await user.click(radio('Yes'));
    expect(radio('Yes').getAttribute('aria-checked')).toBe('true');
    expect(document.querySelectorAll('style:not([data-vite-dev-id])').length).toBe(0);
  });
});
