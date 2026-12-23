import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { t } from '../../messages';
import { SecretField } from './SecretField';

describe('private field submit button', () => {
  const setup = (ok: boolean) => {
    render(<SecretField kind="id" note={null} onSubmit={() => Promise.resolve(ok)} />);
    return userEvent.setup();
  };
  it('says Checking while the answer is out, with the name Send', async () => {
    let finish: (ok: boolean) => void = () => undefined;
    render(<SecretField kind="id" note={null} onSubmit={() => new Promise<boolean>((res) => { finish = res; })} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText(t('f_id')), 'C1042');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    expect(screen.getByRole('button', { name: 'Send' })).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByRole('status')).toHaveTextContent('Checking');
    finish(true);
  });
  it('leaves Checking when the submit fails, so the caller can try again', async () => {
    const user = setup(false);
    await user.type(screen.getByLabelText(t('f_id')), 'C1042');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => { expect(screen.getByRole('button', { name: 'Send' })).not.toHaveAttribute('aria-busy'); });
    expect(screen.getByRole('status')).toHaveTextContent('');
  });
});
