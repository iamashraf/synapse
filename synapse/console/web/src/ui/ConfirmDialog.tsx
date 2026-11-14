import { useState, type ReactNode } from 'react';
import { Button } from './Button';
import { Dialog, DialogBody, DialogFooter } from './Dialog';
import { Field, Input } from './Field';

interface ConfirmDialogProps {
  readonly open: boolean;
  readonly title: string;
  /** What will happen and how many things it touches. Do not ask "Are you sure?". */
  readonly consequence: ReactNode;
  /** Names the result: "Take out of service", not "Confirm". */
  readonly confirmLabel: string;
  readonly tone?: 'default' | 'danger';
  /** Admin-level actions: the user types this (the object's name) to enable the button. */
  readonly requireText?: string;
  readonly onConfirm: () => void;
  readonly onCancel: () => void;
}

function ConfirmForm({
  consequence,
  confirmLabel,
  tone,
  requireText,
  onConfirm,
  onCancel,
}: Omit<ConfirmDialogProps, 'open' | 'title'>) {
  const [typed, setTyped] = useState('');
  const mismatch = requireText !== undefined && typed.trim() !== requireText;
  return (
    <>
      <DialogBody>
        <p>{consequence}</p>
        {requireText !== undefined && (
          <Field label={<>Type <span className="mono">{requireText}</span> to confirm</>}>
            {(control) => (
              <Input
                {...control}
                autoComplete="off"
                value={typed}
                onChange={(event) => {
                  setTyped(event.target.value);
                }}
              />
            )}
          </Field>
        )}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onCancel}>Cancel</Button>
        <Button
          variant={tone === 'danger' ? 'danger-solid' : 'primary'}
          onClick={onConfirm}
          {...(mismatch ? { disabledReason: 'Type the name to enable this.' } : {})}
        >
          {confirmLabel}
        </Button>
      </DialogFooter>
    </>
  );
}

export function ConfirmDialog({ open, title, tone = 'default', onCancel, ...form }: ConfirmDialogProps) {
  return (
    <Dialog open={open} onClose={onCancel} title={title} tone={tone}>
      <ConfirmForm {...form} tone={tone} onCancel={onCancel} />
    </Dialog>
  );
}
