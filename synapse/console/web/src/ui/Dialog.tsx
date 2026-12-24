import { useEffect, useId, useRef, type ReactNode } from 'react';
import { cx } from './cx';
import { Icon } from './Icon';
import { PopupContainer } from './popupLayer';
import './Dialog.css';

interface DialogProps {
  readonly open: boolean;
  /** Called on Escape. The parent owns `open`. */
  readonly onClose: () => void;
  readonly title: string;
  /** `danger` adds the red top bar and icon. */
  readonly tone?: 'default' | 'danger';
  /** Use DialogBody and DialogFooter inside. Content mounts only while open, so its state resets. */
  readonly children: ReactNode;
}

/**
 * A native modal <dialog>: the browser traps focus, makes the page inert and handles Escape.
 * On top of that, focus goes back to the control that opened it, and Escape is handled in code so
 * it behaves the same everywhere.
 */
export function Dialog({ open, onClose, title, tone = 'default', children }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const titleId = useId();

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      dialog.showModal();
      // A scrolling body is itself focusable and would take the first focus: give it to the first control inside.
      const first = document.activeElement?.matches('.body') === true ? document.activeElement.querySelector<HTMLElement>('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])') : null;
      first?.focus();
    } else if (!open && dialog.open) {
      dialog.close();
      opener.current?.focus();
      opener.current = null;
    }
  }, [open]);

  // A parent that drops a dialog still open (it mounts it only while needed) never sets open to false: give focus back on unmount.
  useEffect(() => () => { opener.current?.focus(); }, []);

  return (
    <dialog
      ref={ref}
      className={cx('modal', tone === 'danger' && 'danger-m')}
      aria-labelledby={titleId}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          onClose();
        }
      }}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <header>
        {tone === 'danger' && <Icon name="alert" />}
        <h3 id={titleId}>{title}</h3>
      </header>
      <PopupContainer value={ref}>{open && children}</PopupContainer>
    </dialog>
  );
}

export function DialogBody({ children }: { readonly children: ReactNode }) {
  return <div className="body col g3">{children}</div>;
}

/** Cancel on the left of the action. The destructive action is never the default. */
export function DialogFooter({ children }: { readonly children: ReactNode }) {
  return <footer>{children}</footer>;
}
