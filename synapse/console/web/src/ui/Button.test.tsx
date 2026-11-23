import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { Button } from './Button';
import { IconButton } from './IconButton';

describe('Button', () => {
  it('is a plain button that never submits by accident', () => {
    render(<Button>Save draft</Button>);
    expect(screen.getByRole('button', { name: 'Save draft' }).getAttribute('type')).toBe('button');
  });

  it('calls onClick', async () => {
    const onClick = vi.fn();
    render(<Button onClick={onClick}>Freeze card</Button>);
    await userEvent.click(screen.getByRole('button', { name: 'Freeze card' }));
    expect(onClick).toHaveBeenCalledOnce();
  });

  it('with a disabled reason stays focusable, ignores clicks and shows the reason', async () => {
    const onClick = vi.fn();
    render(
      <Button onClick={onClick} disabledReason="Needs level 2. Caller is level 1.">
        Order replacement
      </Button>,
    );
    const button = screen.getByRole('button', { name: 'Order replacement' });
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(button.getAttribute('aria-describedby')).toBe(screen.getByText(/Needs level 2/).id);
    await userEvent.click(button);
    await userEvent.tab();
    expect(onClick).not.toHaveBeenCalled();
  });

  it('with reasonAs tooltip keeps the reason out of the layout and still describes the button', () => {
    render(<Button disabledReason="Save first." reasonAs="tooltip">Publish v3</Button>);
    const button = screen.getByRole('button', { name: 'Publish v3' });
    const reason = document.getElementById(button.getAttribute('aria-describedby') ?? '');
    expect(reason?.textContent).toBe('Save first.');
    expect(reason?.getAttribute('role')).toBe('tooltip');
    expect(button.getAttribute('aria-disabled')).toBe('true');
    expect(document.querySelector('.btn-reason')).toBeNull();
  });

  it('ignores clicks while loading and says it is busy', async () => {
    const onClick = vi.fn();
    render(
      <Button loading onClick={onClick}>
        Saving
      </Button>,
    );
    const button = screen.getByRole('button', { name: 'Saving' });
    expect(button.getAttribute('aria-busy')).toBe('true');
    await userEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
  });

  it('marks a sensitive action as audited', () => {
    render(
      <Button variant="sensitive" icon="ear">
        Monitor
      </Button>,
    );
    expect(screen.getByRole('button', { name: /Monitor/ }).textContent).toContain('Audited');
  });
});

describe('IconButton', () => {
  it('is named by its label and reports its pressed state', () => {
    render(<IconButton icon="mic-off" label="Mute" pressed />);
    const button = screen.getByRole('button', { name: 'Mute' });
    expect(button.getAttribute('aria-pressed')).toBe('true');
  });

  it('describes itself with a tooltip with the same words', () => {
    render(<IconButton icon="pause" label="Hold" />);
    const button = screen.getByRole('button', { name: 'Hold' });
    expect(screen.getByRole('tooltip', { hidden: true }).id).toBe(button.getAttribute('aria-describedby'));
  });
});
