import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { Button, EmptyState, ErrorState, Icon, SkeletonRows, stepTypeLabel } from '@/ui';
import { kindOf } from '../canvas';
import { messages } from '../messages';
import { useCatalogue } from '../queries';
import './AddStep.css';

const text = messages.editor.palette;

/** "Add step" in the toolbar: a menu of catalogue step types. The parent hides it when the flow is read only. */
export function AddStep({ onAdd }: { readonly onAdd: (type: string) => void }) {
  const query = useCatalogue();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const items = () => [...(root.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];
  const close = () => { setOpen(false); root.current?.querySelector<HTMLElement>('.btn')?.focus(); };
  const types = query.data?.stepTypes ?? [];

  // Opening puts focus on the first item (or the panel when it shows a state instead).
  useEffect(() => { if (open) (items()[0] ?? root.current?.querySelector<HTMLElement>('.flows-addstep-menu'))?.focus(); }, [open, query.data]);
  useEffect(() => {
    if (!open) return undefined;
    const away = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener('pointerdown', away);
    return () => { document.removeEventListener('pointerdown', away); };
  }, [open]);

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') { event.preventDefault(); close(); return; }
    if (event.key === 'Tab') { setOpen(false); return; }
    const all = items();
    const at = all.indexOf(document.activeElement as HTMLElement);
    const next = event.key === 'ArrowDown' ? (at + 1) % all.length : event.key === 'ArrowUp' ? (at <= 0 ? all.length - 1 : at - 1) : event.key === 'Home' ? 0 : event.key === 'End' ? all.length - 1 : undefined;
    if (next === undefined || all.length === 0) return;
    event.preventDefault();
    all[next]?.focus();
  };

  let body;
  if (query.isError) {
    body = <ErrorState title={text.error.title} onRetry={() => { void query.refetch(); }}>{text.error.body}</ErrorState>;
  } else if (!query.data) {
    body = <SkeletonRows label={text.loading} />;
  } else if (types.length === 0) {
    body = <EmptyState title={text.empty.title}>{text.empty.body}</EmptyState>;
  } else {
    body = types.map((t) => (
      <button
        key={t.type}
        type="button"
        role="menuitem"
        tabIndex={-1}
        className={`flows-addstep-item flows-canvas-kind-${kindOf(t.type).group}`}
        aria-label={text.add(stepTypeLabel(t.type))}
        onClick={() => { onAdd(t.type); close(); }}
      >
        <Icon name={kindOf(t.type).icon} />
        {stepTypeLabel(t.type)}
      </button>
    ));
  }

  return (
    <div className="flows-addstep" ref={root} onKeyDown={onKeyDown}>
      <Button
        icon="plus"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => { setOpen((o) => !o); }}
        onKeyDown={(event) => { if (event.key === 'ArrowDown') { event.preventDefault(); setOpen(true); } }}
      >
        {text.button}
      </Button>
      {open && <div className="flows-addstep-menu" role="menu" aria-label={text.label} tabIndex={-1}>{body}</div>}
    </div>
  );
}
