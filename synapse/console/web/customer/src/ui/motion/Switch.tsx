import { useId, type ReactNode } from 'react';

/** A boolean setting. The thumb squashes while pressed. Space or Enter toggles; the state is on aria-checked. */
export function Switch({ checked, onChange, children }: { checked: boolean; onChange: (next: boolean) => void; children: ReactNode }) {
  const id = useId();
  return (
    <span className="switch">
      <button type="button" role="switch" id={id} aria-checked={checked} onClick={() => { onChange(!checked); }}>
        <span className="thumb" aria-hidden="true" />
      </button>
      <label htmlFor={id}>{children}</label>
    </span>
  );
}
