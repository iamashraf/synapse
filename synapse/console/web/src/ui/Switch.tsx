import { type ReactNode } from 'react';
import './Switch.css';

interface SwitchProps {
  readonly checked: boolean;
  readonly onChange: (checked: boolean) => void;
  readonly children: ReactNode;
  readonly disabled?: boolean;
}

/** A boolean setting. A button with role=switch: Space and Enter toggle it natively, and the focus ring is the global one. */
export function Switch({ checked, onChange, children, disabled = false }: SwitchProps) {
  return (
    <button type="button" role="switch" className="sw" aria-checked={checked} aria-disabled={disabled || undefined} onClick={() => { if (!disabled) onChange(!checked); }}>
      <span className="sw-track" aria-hidden="true"><span className="sw-thumb" /></span>
      {children}
    </button>
  );
}
