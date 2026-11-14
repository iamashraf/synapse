import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { ConfirmDialog } from './ConfirmDialog';
import { Dialog, DialogBody, DialogFooter } from './Dialog';

function Harness() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => { setOpen(true); }}>
        Open
      </button>
      <Dialog
        open={open}
        title="Freeze debit card?"
        onClose={() => {
          setOpen(false);
        }}
      >
        <DialogBody>
          <p>The caller cannot use it.</p>
        </DialogBody>
        <DialogFooter>
          <button type="button">Cancel</button>
        </DialogFooter>
      </Dialog>
    </>
  );
}

describe('Dialog', () => {
  it('is hidden until opened, then a named dialog opened with showModal', async () => {
    const showModal = vi.spyOn(HTMLDialogElement.prototype, 'showModal');
    render(<Harness />);
    expect(screen.queryByRole('dialog')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Open' }));
    expect(showModal).toHaveBeenCalledOnce();
    expect(screen.getByRole('dialog', { name: 'Freeze debit card?' })).toBeTruthy();
  });

  it('closes on Escape and returns focus to the control that opened it', async () => {
    render(<Harness />);
    const opener = screen.getByRole('button', { name: 'Open' });
    await userEvent.click(opener);
    screen.getByRole('button', { name: 'Cancel' }).focus();
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it('does not mount its content while closed', () => {
    render(<Harness />);
    expect(screen.queryByText('The caller cannot use it.')).toBeNull();
  });
});

describe('ConfirmDialog', () => {
  function renderConfirm(onConfirm: () => void) {
    render(
      <ConfirmDialog
        open
        tone="danger"
        title="Take it out of service?"
        consequence="This affects 6 live calls."
        requireText="lost-card"
        confirmLabel="Take out of service"
        onConfirm={onConfirm}
        onCancel={() => undefined}
      />,
    );
  }

  it('states the consequence and keeps the destructive action off until the name is typed', async () => {
    const onConfirm = vi.fn();
    renderConfirm(onConfirm);
    expect(screen.getByText('This affects 6 live calls.')).toBeTruthy();
    const confirm = screen.getByRole('button', { name: 'Take out of service' });
    expect(confirm.getAttribute('aria-disabled')).toBe('true');
    await userEvent.click(confirm);
    expect(onConfirm).not.toHaveBeenCalled();

    await userEvent.type(screen.getByRole('textbox'), 'lost-card');
    expect(confirm.getAttribute('aria-disabled')).toBeNull();
    await userEvent.click(confirm);
    expect(onConfirm).toHaveBeenCalledOnce();
  });
});
