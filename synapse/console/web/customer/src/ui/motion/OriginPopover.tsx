import { useEffect, useLayoutEffect, useId, useRef, useState, type ReactNode } from 'react';

/**
 * A small panel that opens from its button: it grows out of the point of the button nearest the panel, so the
 * motion starts where the eye already is. Escape or a press outside closes it and focus returns to the button.
 * No exit animation: the panel unmounts at once.
 */
export function OriginPopover({ label, children }: { label: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const b = button.current?.getBoundingClientRect();
    const p = panel.current;
    const r = p?.getBoundingClientRect();
    if (!open || !b || !p || !r || r.width === 0 || r.height === 0) return;
    const x = ((b.left + b.width / 2 - r.left) / r.width) * 100;
    const y = ((b.top + b.height / 2 - r.top) / r.height) * 100;
    p.style.setProperty('--origin', `${String(Math.max(0, Math.min(100, x)))}% ${String(Math.max(0, Math.min(100, y)))}%`);
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const close = (refocus: boolean) => { setOpen(false); if (refocus) button.current?.focus(); };
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') close(true); };
    const away = (e: PointerEvent) => { if (e.target instanceof Node && !panel.current?.contains(e.target) && !button.current?.contains(e.target)) close(false); };
    document.addEventListener('keydown', key);
    document.addEventListener('pointerdown', away);
    return () => { document.removeEventListener('keydown', key); document.removeEventListener('pointerdown', away); };
  }, [open]);

  return (
    <span className="popwrap">
      <button type="button" ref={button} className="btn sm" aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => { setOpen((o) => !o); }}>{label}</button>
      {open ? <div ref={panel} id={id} role="group" aria-label={label} className="pop">{children}</div> : null}
    </span>
  );
}
