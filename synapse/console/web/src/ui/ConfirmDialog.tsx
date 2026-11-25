import { useEffect, useRef, useState, type ReactNode } from 'react';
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
  /** Extra controls between the consequence and the footer, such as a picker. */
  readonly children?: ReactNode;
  /** A refusal or failure from the server (a Banner); the dialog stays open under it. */
  readonly problem?: ReactNode;
  /** The action is not possible in this state: the button stays focusable and says why. */
  readonly disabledReason?: string;
  /** The request is running: the action button shows busy and ignores clicks. */
  readonly busy?: boolean;
  readonly onConfirm: () => void;
  readonly onCancel: () => void;
}

function ConfirmForm({
  consequence,
  confirmLabel,
  tone,
  requireText,
  children,
  problem,
  busy = false,
  disabledReason,
  onConfirm,
  onCancel,
}: Omit<ConfirmDialogProps, 'open' | 'title'>) {
  const [typed, setTyped] = useState('');
  // A second click can land before `busy` renders: a ref blocks it at once and clears when the request ends.
  const sent = useRef(false);
  useEffect(() => { if (!busy) sent.current = false; }, [busy]);
  const mismatch = requireText !== undefined && typed.trim() !== requireText;
  return (
    <>
      <DialogBody>
        {children}
        <p>{consequence}</p>
        {problem}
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
          loading={busy}
          onClick={() => { if (sent.current) return; sent.current = true; onConfirm(); }}
          {...(mismatch ? { disabledReason: 'Type the name to enable this.' } : disabledReason !== undefined ? { disabledReason } : {})}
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
