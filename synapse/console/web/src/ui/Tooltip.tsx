import { cloneElement, useId, useState, type ReactElement } from 'react';
import './Tooltip.css';

interface TooltipProps {
  readonly text: string;
  /** One focusable element. It gets aria-describedby. Never hide required information in a tooltip. */
  readonly children: ReactElement<{ 'aria-describedby'?: string }>;
}

/** Shows on hover and on focus. Escape hides it while it is showing (WCAG 1.4.13). */
export function Tooltip({ text, children }: TooltipProps) {
  const id = useId();
  const [dismissed, setDismissed] = useState(false);
  const reset = () => {
    setDismissed(false);
  };
  return (
    <span
      className="tip"
      data-dismissed={dismissed || undefined}
      onKeyDown={(event) => {
        if (event.key === 'Escape') setDismissed(true);
      }}
      onMouseLeave={reset}
      onBlur={reset}
    >
      {cloneElement(children, { 'aria-describedby': id })}
      <span role="tooltip" id={id} className="tip-text">
        {text}
      </span>
    </span>
  );
}
