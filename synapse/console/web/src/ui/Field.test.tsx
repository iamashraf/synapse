import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { Field, Input, Select } from './Field';

describe('Field', () => {
  it('labels its control and links the hint', () => {
    render(
      <Field label="Name" hint="As on the card.">
        {(control) => <Input {...control} />}
      </Field>,
    );
    const input = screen.getByLabelText('Name');
    expect(input.getAttribute('aria-describedby')).toBe(screen.getByText('As on the card.').id);
    expect(input.getAttribute('aria-invalid')).toBeNull();
  });

  it('replaces the hint with the error and marks the control invalid', () => {
    render(
      <Field label="Timeout" hint="Seconds." error="Enter a number from 1 to 60.">
        {(control) => <Input {...control} />}
      </Field>,
    );
    const input = screen.getByLabelText('Timeout');
    expect(input.getAttribute('aria-invalid')).toBe('true');
    expect(input.getAttribute('aria-describedby')).toBe(screen.getByText(/Enter a number/).id);
    expect(screen.queryByText('Seconds.')).toBeNull();
  });

  it('works with a native select and the keyboard', async () => {
    render(
      <Field label="Queue">
        {(control) => (
          <Select {...control} defaultValue="cards">
            <option value="cards">Cards</option>
            <option value="accounts">Accounts</option>
          </Select>
        )}
      </Field>,
    );
    const select = screen.getByLabelText('Queue');
    await userEvent.selectOptions(select, 'accounts');
    expect((select as HTMLSelectElement).value).toBe('accounts');
  });
});
