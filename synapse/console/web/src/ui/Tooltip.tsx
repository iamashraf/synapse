import { Tooltip as Base } from '@base-ui/react/tooltip';
import { cloneElement, useId, type ReactElement } from 'react';
import { cx } from './cx';
import { POSITIONER, usePopupContainer } from './popupLayer';
import './Popup.css';
import './Tooltip.css';

interface TooltipProps {
  readonly text: string;
  /** One focusable element. It gets aria-describedby. Never hide required information in a tooltip. */
  readonly children: ReactElement<{ 'aria-describedby'?: string; 'data-tip'?: string }>;
  /** Where it opens; it flips when there is no room. */
  readonly side?: 'top' | 'bottom' | 'right' | 'left';
  /** A hook for a screen that must hide its tooltips in one layout (the rail in drawer mode). */
  readonly className?: string;
}

/**
 * Shows on hover and on focus after a short delay, portaled and collision-aware (ADR 0084). Escape or a click hides it (WCAG 1.4.13).
 * The description lives in an always-present span, so it is read without hovering; the visible popup is aria-hidden to avoid saying it twice.
 */
export function Tooltip({ text, children, side = 'bottom', className }: TooltipProps) {
  const id = useId();
  const container = usePopupContainer();
  return (
    <Base.Root>
      <Base.Trigger delay={120} render={cloneElement(children, { 'aria-describedby': id, 'data-tip': '' })} />
      <span role="tooltip" id={id} className="sr">{text}</span>
      <Base.Portal {...(container ? { container } : {})}>
        <Base.Positioner {...POSITIONER} side={side}>
          <Base.Popup className={cx('tip-pop', className)} aria-hidden="true">{text}</Base.Popup>
        </Base.Positioner>
      </Base.Portal>
    </Base.Root>
  );
}
