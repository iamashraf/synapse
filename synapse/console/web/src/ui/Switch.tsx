import { type ReactNode } from 'react';
import './Switch.css';

interface SwitchProps {
  readonly checked: boolean;
  readonly onChange: (checked: boolean) => void;
  readonly children: ReactNode;
  readonly disabled?: boolean;
  /** Header and toolbar size (the small text of the label it replaces). */
  readonly size?: 'sm';
}

/** A boolean setting. A button with role=switch: Space and Enter toggle it natively, and the focus ring is the global one. */
export function Switch({ checked, onChange, children, disabled = false, size }: SwitchProps) {
  return (
    <button type="button" role="switch" className={size === undefined ? 'sw' : `sw ${size}`} aria-checked={checked} aria-disabled={disabled || undefined} onClick={() => { if (!disabled) onChange(!checked); }}>
      <span className="sw-track" aria-hidden="true"><span className="sw-thumb" /></span>
      {children}
    </button>
  );
}
