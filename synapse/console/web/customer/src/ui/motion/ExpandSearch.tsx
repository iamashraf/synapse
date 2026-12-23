import { useEffect, useRef, useState } from 'react';
import { Icon } from '../Icon';

/**
 * A filter box that opens from a labelled button. The label stays visible, so the control is never icon-only.
 * Escape clears and closes it; leaving it empty closes it. The box has a real label for screen readers.
 */
export function ExpandSearch({ label, value, onChange }: { label: string; value: string; onChange: (next: string) => void }) {
  const [open, setOpen] = useState(value !== '');
  const button = useRef<HTMLButtonElement>(null);
  const refocus = useRef(false);
  useEffect(() => {
    if (!open && refocus.current) { refocus.current = false; button.current?.focus(); }
  }, [open]);
  return (
    <div className="xsearch">
      {open ? (
        <div className="xfield">
          <label className="sr" htmlFor="xsearch-in">{label}</label>
          <Icon name="search" small />
          <input
            id="xsearch-in" className="in" type="search" autoFocus value={value}
            onChange={(e) => { onChange(e.target.value); }}
            onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); refocus.current = true; onChange(''); setOpen(false); } }}
            onBlur={() => { if (value === '') setOpen(false); }}
          />
        </div>
      ) : (
        <button type="button" ref={button} className="btn sm" aria-expanded="false" onClick={() => { setOpen(true); }}>
          <Icon name="search" small />{label}
        </button>
      )}
    </div>
  );
}
