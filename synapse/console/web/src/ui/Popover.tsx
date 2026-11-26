import { Popover as Base } from '@base-ui/react/popover';
import type { ReactElement, ReactNode } from 'react';
import { POSITIONER, usePopupContainer } from './popupLayer';
import './Popup.css';

interface PopoverProps {
  /** The button that opens it, as an element; Popover adds aria-expanded, aria-haspopup and the handlers. */
  readonly trigger: ReactElement;
  /** The popup's accessible name (it is a non-modal dialog). */
  readonly label: string;
  readonly children: ReactNode;
}

/** A non-modal dialog anchored to its trigger: Escape and an outside click close it, focus goes back to the trigger. */
export function Popover({ trigger, label, children }: PopoverProps) {
  const container = usePopupContainer();
  return (
    <Base.Root>
      <Base.Trigger render={trigger} />
      <Base.Portal {...(container ? { container } : {})}>
        <Base.Positioner {...POSITIONER} align="end">
          <Base.Popup className="pop pop-panel" aria-label={label}>
            {children}
          </Base.Popup>
        </Base.Positioner>
      </Base.Portal>
    </Base.Root>
  );
}
