import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { EmptyState, ErrorState, Icon, IconButton, SkeletonRows, stepTypeLabel } from '@/ui';
import { kindOf } from '../canvas';
import { messages } from '../messages';
import { useCatalogue } from '../queries';
import './Palette.css';

const text = messages.editor.palette;
const groupOf: Readonly<Record<string, keyof typeof text.groups>> = { agent: 'talk', say: 'talk', collect: 'talk', confirm: 'act', action: 'act', escalate: 'finish', end: 'finish' };
const order = ['talk', 'act', 'finish', 'other'] as const;
/** Catalogue order is the server's; the flyout lists the known types the way the mockup does, then the rest. */
const rank = (type: string) => { const at = Object.keys(groupOf).indexOf(type); return at < 0 ? Number.MAX_SAFE_INTEGER : at; };

/** The step-type flyout over the canvas. Click or Enter adds a step; Escape closes. It overlays the canvas, so it never takes canvas width. */
interface Props {
  readonly open: boolean;
  readonly onClose: () => void;
  /** Focus or a click went elsewhere: close without taking focus back. `next` is where it went. */
  readonly onLeave: (next: Node) => void;
  readonly onAdd: (type: string) => void;
}

export function Palette({ open, onClose, onLeave, onAdd }: Props) {
  return open ? <Flyout onClose={onClose} onLeave={onLeave} onAdd={onAdd} /> : null;
}

function Flyout({ onClose, onLeave, onAdd }: Omit<Props, 'open'>) {
  const query = useCatalogue();
  const [search, setSearch] = useState('');
  const root = useRef<HTMLElement>(null);
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => { field.current?.focus(); }, []);
  useEffect(() => {
    const away = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) onLeave(event.target as Node); };
    document.addEventListener('pointerdown', away);
    return () => { document.removeEventListener('pointerdown', away); };
  }, [onLeave]);

  const needle = search.trim().toLowerCase();
  const types = [...(query.data?.stepTypes ?? [])].sort((a, b) => rank(a.type) - rank(b.type)).map((t) => ({ type: t.type, label: stepTypeLabel(t.type), about: text.about[t.type] ?? '', group: groupOf[t.type] ?? 'other' }));
  const shown = types.filter((t) => needle === '' || `${t.label} ${t.about}`.toLowerCase().includes(needle));
  const items = () => [...(root.current?.querySelectorAll<HTMLElement>('input, .flows-flyout-item') ?? [])];
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); onClose(); return; }
    if (event.key === 'Tab') {
      // Tab past either end leaves the flyout: close it and let focus move on.
      const ends = [...(root.current?.querySelectorAll<HTMLElement>('button, input') ?? [])];
      if (document.activeElement === ends[event.shiftKey ? 0 : ends.length - 1]) onLeave(document.activeElement);
      return;
    }
    const all = items();
    const at = all.indexOf(document.activeElement as HTMLElement);
    const next = event.key === 'ArrowDown' ? Math.min(at + 1, all.length - 1) : event.key === 'ArrowUp' ? Math.max(at - 1, 0) : undefined;
    if (next === undefined) return;
    event.preventDefault();
    all[next]?.focus();
  };

  let body;
  if (query.isError) body = <ErrorState title={text.error.title} onRetry={() => { void query.refetch(); }}>{text.error.body}</ErrorState>;
  else if (!query.data) body = <SkeletonRows label={text.loading} />;
  else if (types.length === 0) body = <EmptyState title={text.empty.title}>{text.empty.body}</EmptyState>;
  else if (shown.length === 0) body = <p className="hint">{text.noMatch}</p>;
  else {
    body = order.map((group) => {
      const mine = shown.filter((t) => t.group === group);
      if (mine.length === 0) return null;
      return (
        <section key={group} className="flows-flyout-group" role="group" aria-label={text.groups[group]}>
          <h4>{text.groups[group]}</h4>
          {mine.map((t) => (
            <button key={t.type} type="button" className={`flows-flyout-item flows-canvas-kind-${kindOf(t.type).group}`} aria-label={text.add(t.label)} onClick={() => { onAdd(t.type); }}>
              <span className="flows-flyout-icon"><Icon name={kindOf(t.type).icon} /></span>
              <span><b>{t.label}</b>{t.about !== '' && <small>{t.about}</small>}</span>
            </button>
          ))}
        </section>
      );
    });
  }

  return (
    <aside ref={root} className="flows-flyout" aria-label={text.flyout} onKeyDown={onKeyDown} onBlur={(event) => { const next = event.relatedTarget; if (next instanceof Node && !event.currentTarget.contains(next)) onLeave(next); }}>
      <div className="flows-flyout-head">
        <h3>{text.flyout}</h3>
        <IconButton icon="x" label={text.close} onClick={onClose} />
      </div>
      <div className="flows-flyout-search">
        <Icon name="search" size="sm" />
        <input ref={field} type="search" className="in" aria-label={text.search} placeholder={text.search} value={search} onChange={(event) => { setSearch(event.target.value); }} />
      </div>
      <p className="hint">{text.hint}</p>
      <div className="flows-flyout-list">{body}</div>
    </aside>
  );
}
