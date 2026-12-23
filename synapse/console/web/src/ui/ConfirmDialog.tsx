import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button, type ButtonProgress } from './Button';
import { Dialog, DialogBody, DialogFooter } from './Dialog';
import { Field, Input } from './Field';
import { HoldToConfirm } from './HoldToConfirm';
import { useMediaQuery } from './useMediaQuery';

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
  /** The real stages of the request: the action button shows them while busy. */
  readonly progress?: ButtonProgress;
  /** Adds hold-to-confirm beside the plain button (the plain button always stays). For irreversible actions. */
  readonly hold?: boolean;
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
  progress,
  hold = false,
  disabledReason,
  onConfirm,
  onCancel,
}: Omit<ConfirmDialogProps, 'open' | 'title'>) {
  const [typed, setTyped] = useState('');
  // A second click can land before `busy` renders: a ref blocks it at once and clears when the request ends.
  const sent = useRef(false);
  useEffect(() => { if (!busy) sent.current = false; }, [busy]);
  const still = useMediaQuery('(prefers-reduced-motion: reduce)');
  const fire = () => { if (sent.current) return; sent.current = true; onConfirm(); };
  const mismatch = requireText !== undefined && typed.trim() !== requireText;
  const blocked = busy ? 'Working.' : mismatch ? 'Type the name to enable this.' : disabledReason;
  return (
    <>
      <DialogBody>
        {children}
        <p>{consequence}</p>
        {problem}
        {hold && !still && <p className="sm muted">Hold to confirm, or press {confirmLabel}.</p>}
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
        {hold && <HoldToConfirm onConfirm={fire} label={`Hold to ${confirmLabel.charAt(0).toLowerCase()}${confirmLabel.slice(1)}`} disabledReason={blocked} />}
        <Button
          variant={tone === 'danger' ? 'danger-solid' : 'primary'}
          loading={busy}
          {...(progress === undefined ? {} : { progress })}
          onClick={fire}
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
