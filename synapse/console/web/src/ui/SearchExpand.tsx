import { useEffect, useRef, useState } from 'react';
import { IconButton } from './IconButton';
import './SearchExpand.css';

interface SearchProps {
  /** Names the field and its button: "Search documents". */
  readonly label: string;
  readonly value: string;
  readonly onChange: (value: string) => void;
}

/** A search icon that opens into a field. The slot keeps the field's full width, so opening moves nothing. Escape clears and closes; leaving it empty closes it. */
export function SearchExpand({ label, value, onChange }: SearchProps) {
  const [open, setOpen] = useState(value !== '');
  const input = useRef<HTMLInputElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  useEffect(() => {
    if (open) input.current?.focus();
    else if (returnFocus.current) { returnFocus.current = false; button.current?.focus(); }
  }, [open]);
  return (
    <div className="search-slot">
      <div className="search-x" data-open={open || undefined}>
        {open ? (
          <input
            ref={input}
            type="search"
            className="in"
            aria-label={label}
            value={value}
            autoComplete="off"
            onChange={(e) => { onChange(e.target.value); }}
            onBlur={() => { if (value === '') setOpen(false); }}
            onKeyDown={(e) => {
              if (e.key !== 'Escape') return;
              e.stopPropagation();
              onChange('');
              returnFocus.current = true;
              setOpen(false);
            }}
          />
        ) : (
          <IconButton ref={button} icon="search" label={label} aria-expanded={false} onClick={() => { setOpen(true); }} />
        )}
      </div>
    </div>
  );
}
