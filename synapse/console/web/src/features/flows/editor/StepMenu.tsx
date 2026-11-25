import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { Icon, IconButton } from '@/ui';
import { messages } from '../messages';

const m = messages.editor.inspector;

export interface MenuProps { readonly isStart: boolean; readonly why: string | undefined; readonly onStart: () => void; readonly onDelete: () => void }

/** "Step actions": Make start step and Delete step. A blocked item stays focusable and says why. */
export function StepMenu({ isStart, why, onStart, onDelete }: MenuProps) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const ids = [useId(), useId()];
  const items = () => [...(root.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];
  const close = (back: boolean) => { setOpen(false); if (back) root.current?.querySelector<HTMLElement>('button')?.focus(); };
  useEffect(() => { if (open) items()[0]?.focus(); }, [open]);
  useEffect(() => {
    if (!open) return undefined;
    const away = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener('pointerdown', away);
    return () => { document.removeEventListener('pointerdown', away); };
  }, [open]);
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(true); return; }
    if (event.key === 'Tab') { setOpen(false); return; }
    const all = items();
    const at = all.indexOf(document.activeElement as HTMLElement);
    const next = event.key === 'ArrowDown' ? (at + 1) % all.length : event.key === 'ArrowUp' ? (at <= 0 ? all.length - 1 : at - 1) : undefined;
    if (next === undefined) return;
    event.preventDefault();
    all[next]?.focus();
  };
  const blockedStart = why ?? (isStart ? m.isStart : undefined);
  const blockedDelete = why ?? (isStart ? m.deleteStartReason : undefined);
  const item = (label: string, blocked: string | undefined, id: string, run: () => void, back: boolean) => (
    <>
      <button type="button" role="menuitem" tabIndex={-1} className="flows-menu-item" aria-disabled={blocked !== undefined || undefined} aria-describedby={blocked === undefined ? undefined : id} onClick={() => { if (blocked !== undefined) return; run(); close(back); }}>{label}</button>
      {blocked !== undefined && <span id={id} className="flows-menu-reason"><Icon name="lock" size="sm" /> {blocked}</span>}
    </>
  );
  return (
    <div className="flows-menu" ref={root} onKeyDown={onKeyDown}>
      <IconButton icon="chevron-down" label={m.stepActions} aria-haspopup="menu" aria-expanded={open} onClick={() => { setOpen((o) => !o); }} />
      {open && (
        <div className="flows-menu-list" role="menu" aria-label={m.stepActions}>
          {item(m.makeStart, blockedStart, ids[0] ?? '', onStart, true)}
          {item(m.deleteStep, blockedDelete, ids[1] ?? '', onDelete, false)}
        </div>
      )}
    </div>
  );
}
